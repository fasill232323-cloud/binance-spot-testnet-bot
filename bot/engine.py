"""الحلقة الرئيسية: تحديث المخاطر -> إدارة المراكز -> لقطة رصيد -> تقييم الدخول عند إغلاق شمعة جديدة."""
import json
import signal as os_signal
import time
from datetime import datetime, timezone
from typing import Any, Dict, List

import ccxt

from .exchange import build_data_exchange, build_trading_exchange, call_with_retry
from .execution import ExecutionUncertain, Fill, OrderExecutor
from .indicators import add_htf_indicators, add_ltf_indicators
from .market_data import MarketData
from .risk import RiskManager
from .storage import Storage
from .strategy import evaluate_entry, exit_signal


def _iso(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%SZ")


class Engine:
    def __init__(self, cfg, log, trading_exchange=None, data_exchange=None):
        self.cfg = cfg
        self.log = log
        self.db = Storage(cfg.db_path)
        self.trade_ex = trading_exchange or build_trading_exchange(cfg)
        self.data_ex = data_exchange or build_data_exchange(cfg, self.trade_ex)
        self.md = MarketData(self.data_ex, cfg, log)          # بيانات الإشارة
        self.exec_md = MarketData(self.trade_ex, cfg, log)    # أسعار منصة التنفيذ
        self.risk = RiskManager(cfg, self.db, log)
        self.exe = OrderExecutor(self.trade_ex, cfg, self.db, log)
        self.mode = "DRY_RUN" if cfg.dry_run else ("TESTNET" if cfg.use_testnet else "LIVE")
        self.tf_s = self.trade_ex.parse_timeframe(cfg.timeframe)
        self.running = True
        self.last_snapshot = 0.0
        self.end_time = 0.0

    # ---------------- التشغيل ----------------
    def startup(self) -> None:
        call_with_retry(self.trade_ex.load_markets, log=self.log)
        if self.data_ex is not self.trade_ex:
            call_with_retry(self.data_ex.load_markets, log=self.log)
        for s in self.cfg.symbols:
            if s not in self.trade_ex.markets:
                raise ValueError(f"{s} غير متاح على منصة التنفيذ")
            if s not in self.data_ex.markets:
                raise ValueError(f"{s} غير متاح على مصدر البيانات")
        if not self.cfg.dry_run:
            quote = self.cfg.symbols[0].split("/")[1]
            free = self.exe.free_balance(quote)  # يتحقق أيضًا من صحة المفاتيح
            if free < self.cfg.allocated_capital:
                self.log.warning(f"free {quote}={free:.2f} < ALLOCATED_CAPITAL={self.cfg.allocated_capital}")
        started = self.db.get_state("run_started")
        if started is None:
            started = time.time()
            self.db.set_state("run_started", started)
        self.end_time = float(started) + self.cfg.run_days * 86400
        self.log.info(f"START mode={self.mode} symbols={self.cfg.symbols} tf={self.cfg.timeframe}/"
                      f"{self.cfg.trend_timeframe} data={self.cfg.signal_data_source} "
                      f"run_until={_iso(self.end_time)} cash={self.risk.cash:.2f}")
        self.reconcile()

    def run(self) -> None:
        os_signal.signal(os_signal.SIGINT, self._stop)
        os_signal.signal(os_signal.SIGTERM, self._stop)
        self.startup()
        while self.running:
            now = time.time()
            if now >= self.end_time:
                self.log.info("run period finished -> flattening and stopping")
                self.flatten("end_of_test")
                break
            try:
                self.cycle(now)
            except ExecutionUncertain as exc:
                self.log.error(f"execution uncertain for {exc}; entries blocked; will reconcile")
            except ccxt.AuthenticationError as exc:
                self.log.critical(f"authentication error, stopping: {exc}")
                break
            except Exception as exc:  # لا نسمح لخطأ واحد بإسقاط البوت مع مراكز مفتوحة
                self.log.exception(f"cycle error: {exc}")
                time.sleep(10)
            self._sleep(self.cfg.poll_seconds)
        self.log.info("STOPPED. open positions: "
                      f"{[(p['id'], p['symbol']) for p in self.db.get_open_positions()]}")

    def run_once(self) -> int:
        """دورة واحدة ثم خروج (للتشغيل المجدول كل 15 دقيقة، مثل GitHub Actions).
        الحالة كلها في SQLite، وأوامر الوقف على المنصة تحمي المراكز بين التشغيلات."""
        code = 0
        try:
            self.startup()
            now = time.time()
            if now >= self.end_time:
                self.log.info("run period finished -> flattening")
                self.flatten("end_of_test")
            else:
                self.cycle(now)
        except ExecutionUncertain as exc:
            self.log.error(f"execution uncertain for {exc}; entries blocked until reconcile")
        except ccxt.AuthenticationError as exc:
            self.log.critical(f"authentication error: {exc}")
            code = 2
        except Exception as exc:
            self.log.exception(f"cycle error: {exc}")
            code = 1
        finally:
            open_pos = self.db.get_open_positions()
            self.log.info(f"tick done: cash={self.risk.cash:.2f} open={[(p['id'], p['symbol']) for p in open_pos]}")
            self.db.conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            self.db.conn.close()
        return code

    def _stop(self, *_: Any) -> None:
        self.log.warning("stop signal received; exiting after current cycle (positions keep exchange stops)")
        self.running = False

    def _sleep(self, seconds: float) -> None:
        end = time.time() + seconds
        while self.running and time.time() < end:
            time.sleep(min(1.0, max(0.0, end - time.time())))

    # ---------------- الدورة ----------------
    def cycle(self, now: float) -> None:
        if self.db.get_state("uncertain_orders"):
            self.reconcile()
        prices = {s: self.exec_md.last_price(s) for s in self.cfg.symbols}
        open_positions = self.db.get_open_positions()
        equity = self.equity(prices, open_positions)
        events = self.risk.update(equity, now)
        if events["kill_switch_triggered"] or self.db.get_state("kill_switch"):
            self.flatten("kill_switch")
            self.running = False
            return
        if events["daily_stop_triggered"] and self.cfg.flatten_on_daily_stop:
            self.flatten("daily_max_loss")

        for pos in self.db.get_open_positions():
            self.manage_position(pos, prices[pos["symbol"]], now)

        if now - self.last_snapshot >= self.cfg.equity_snapshot_minutes * 60:
            open_positions = self.db.get_open_positions()
            eq = self.equity(prices, open_positions)
            self.db.add_equity_snapshot(now, eq, self.risk.cash, len(open_positions), prices)
            self.last_snapshot = now

        for symbol in self.cfg.symbols:
            self.on_new_bar(symbol, now, prices[symbol])

    def equity(self, prices: Dict[str, float], open_positions: List[Dict[str, Any]]) -> float:
        return self.risk.cash + sum(p["qty"] * prices[p["symbol"]] for p in open_positions)

    # ---------------- الشموع والدخول ----------------
    def on_new_bar(self, symbol: str, now: float, exec_price: float) -> None:
        last_bars = self.db.get_state("last_bar", {})
        last_ts = int(last_bars.get(symbol, 0))
        if last_ts and now * 1000 < last_ts + 2 * self.tf_s * 1000 + 3000:
            return  # لم تُغلق شمعة جديدة بعد (هامش 3 ثوان)
        ltf_raw = self.md.closed_ohlcv(symbol, self.cfg.timeframe, 400)
        if ltf_raw.empty or int(ltf_raw["ts"].iloc[-1]) <= last_ts:
            return
        htf_raw = self.md.closed_ohlcv(symbol, self.cfg.trend_timeframe, 300)
        ltf = add_ltf_indicators(ltf_raw, self.cfg)
        htf = add_htf_indicators(htf_raw, self.cfg)
        bar_ts = int(ltf["ts"].iloc[-1])
        last_bars[symbol] = bar_ts
        self.db.set_state("last_bar", last_bars)

        held = [p for p in self.db.get_open_positions() if p["symbol"] == symbol]
        reason = exit_signal(ltf, self.cfg)
        for pos in held:
            if reason and int(pos["entry_bar_ts"]) < bar_ts:
                self.close_position(pos, reason, exec_price, exec_price)
        if held:
            return  # مركز واحد لكل رمز

        allowed, why = self.risk.can_open(now, len(self.db.get_open_positions()))
        if not allowed:
            self.log.info(f"{symbol} bar {_iso(bar_ts / 1000)}: entries blocked ({why})")
            return
        liq = self.md.liquidity(symbol)
        sig = evaluate_entry(ltf, htf, liq, self.cfg)
        if sig.action != "BUY":
            self.log.info(f"{symbol} bar {_iso(bar_ts / 1000)}: no entry -> {', '.join(sig.reasons)}")
            return
        self.open_position(symbol, sig, liq)

    def open_position(self, symbol: str, sig, liq: Dict[str, float]) -> None:
        price_now = self.exec_md.last_price(symbol)
        deviation_bps = (price_now - sig.price) / sig.price * 10_000
        if deviation_bps > self.cfg.max_entry_deviation_bps:
            self.log.info(f"{symbol}: skip, price ran {deviation_bps:.1f}bps above signal")
            return
        if price_now <= sig.stop:
            self.log.info(f"{symbol}: skip, price already at/below stop")
            return
        prices = {s: (price_now if s == symbol else self.exec_md.last_price(s)) for s in self.cfg.symbols}
        equity = self.equity(prices, self.db.get_open_positions())
        market = self.trade_ex.market(symbol)
        qty, why = self.risk.position_size(equity, price_now, sig.stop, market,
                                           lambda q: self.trade_ex.amount_to_precision(symbol, q))
        if qty <= 0:
            self.log.info(f"{symbol}: skip, sizing -> {why}")
            return
        base = symbol.split("/")[0]
        client_id = f"fs-b-{base}-{sig.bar_ts // 1000}"[:36]
        plan = {"signal_price": sig.price, "stop": sig.stop, "take_profit": sig.take_profit,
                "atr": sig.atr, "bar_ts": sig.bar_ts, "reasons": sig.reasons,
                "liq": {k: round(v, 2) for k, v in liq.items()}}
        self.log.info(f"{symbol}: BUY signal price={sig.price:.4f} stop={sig.stop:.4f} "
                      f"tp={sig.take_profit:.4f} qty={qty} equity={equity:.2f}")
        fill = self.exe.market(symbol, "buy", qty, price_now, price_now, client_id, plan)
        if fill is None:
            return
        self.adopt_entry(symbol, fill, plan, expected_price=price_now)

    def adopt_entry(self, symbol: str, fill: Fill, plan: Dict[str, Any], expected_price: float) -> None:
        if self.db.position_by_entry_client_id(fill.client_id):
            return
        cost = fill.qty * fill.avg_price + fill.fee_quote
        held_qty = fill.qty - fill.fee_base
        self.risk.adjust_cash(-cost)
        slippage_bps = (fill.avg_price - expected_price) / expected_price * 10_000
        pos_id = self.db.open_position(
            symbol=symbol, status="OPEN", mode=self.mode, entry_time=time.time(),
            entry_bar_ts=int(plan["bar_ts"]), signal_price=plan["signal_price"], entry_price=fill.avg_price,
            qty=held_qty, cost_quote=cost, initial_stop=plan["stop"], stop=plan["stop"],
            take_profit=plan["take_profit"], atr=plan["atr"], entry_fee=fill.fee_quote,
            entry_slippage_bps=slippage_bps, entry_reason=json.dumps(plan["reasons"]),
            entry_client_id=fill.client_id)
        self.log.info(f"OPENED #{pos_id} {symbol} qty={held_qty} @ {fill.avg_price:.4f} "
                      f"fee={fill.fee_quote:.4f} slip={slippage_bps:.1f}bps cash={self.risk.cash:.2f}")
        pos = self.db.get_position(pos_id)
        if fill.avg_price <= plan["stop"]:
            self.close_position(pos, "filled_below_stop", fill.avg_price, fill.avg_price)
            return
        self._place_stop(pos)

    def _place_stop(self, pos: Dict[str, Any]) -> None:
        if self.cfg.dry_run:
            return
        seq = int(pos["stop_order_seq"] or 0) + 1
        self.db.update_position(pos["id"], stop_order_seq=seq, stop_order_id=None)
        cid = f"fs-sl-{pos['id']}-{seq}"
        try:
            order_id = self.exe.place_stop_loss(pos["symbol"], pos["qty"], pos["stop"], cid, {"pos_id": pos["id"]})
        except ExecutionUncertain:
            order_id = None
        self.db.update_position(pos["id"], stop_order_id=order_id)
        if order_id is None:
            self.log.error(f"#{pos['id']}: protective stop NOT confirmed; bot enforces stop client-side")

    # ---------------- إدارة المراكز ----------------
    def manage_position(self, pos: Dict[str, Any], price: float, now: float) -> None:
        symbol = pos["symbol"]
        # 1) وقف المنصة (وضع Testnet): هل نُفّذ أو أُلغي؟
        if not self.cfg.dry_run and pos["stop_order_id"]:
            order = self.exe.fetch_order(symbol, pos["stop_order_id"])
            status = order.get("status")
            if status == "closed":
                fill = self.exe.fill_from_order(symbol, "sell", f"fs-sl-{pos['id']}-{pos['stop_order_seq']}", order)
                self.exe.store_fill(fill)
                self.finalize_exit(pos, fill, "stop_loss_exchange", pos["stop"])
                return
            if status in ("canceled", "expired", "rejected"):
                self.log.warning(f"#{pos['id']}: exchange stop {status}; re-placing")
                self._place_stop(pos)
                pos = self.db.get_position(pos["id"])

        # 2) وقف الخسارة على جانب البوت (وضع المحاكاة، أو احتياطي إن قفز السعر فوق stop-limit)
        if price <= pos["stop"]:
            reason = "breakeven_stop" if pos["stop"] >= pos["entry_price"] else "stop_loss"
            self.close_position(pos, reason, pos["stop"], price)
            return
        if price >= pos["take_profit"]:
            self.close_position(pos, "take_profit", pos["take_profit"], price)
            return
        bars_held = (now - pos["entry_time"]) / self.tf_s
        if bars_held >= self.cfg.hold_bars:
            self.close_position(pos, "time_stop", price, price)
            return
        # 3) نقل الوقف إلى التعادل بعد ربح 1R
        r_unit = pos["entry_price"] - pos["initial_stop"]
        breakeven = pos["entry_price"] * (1 + 2 * self.cfg.fee_rate)
        if (self.cfg.use_breakeven and pos["stop"] < breakeven
                and price >= pos["entry_price"] + self.cfg.breakeven_at_r * r_unit):
            self.log.info(f"#{pos['id']}: move stop to breakeven {breakeven:.4f}")
            if not self.cfg.dry_run and pos["stop_order_id"]:
                order = self.exe.cancel(symbol, pos["stop_order_id"])
                if order.get("status") == "closed":
                    fill = self.exe.fill_from_order(symbol, "sell", f"fs-sl-{pos['id']}-{pos['stop_order_seq']}", order)
                    self.exe.store_fill(fill)
                    self.finalize_exit(pos, fill, "stop_loss_exchange", pos["stop"])
                    return
            self.db.update_position(pos["id"], stop=breakeven, stop_order_id=None)
            self._place_stop(self.db.get_position(pos["id"]))

    def close_position(self, pos: Dict[str, Any], reason: str, expected_price: float, market_price: float) -> bool:
        pos = self.db.get_position(pos["id"])
        if pos is None or pos["status"] != "OPEN":
            return True
        symbol, base = pos["symbol"], pos["symbol"].split("/")[0]
        qty = pos["qty"]
        if not self.cfg.dry_run:
            if pos["stop_order_id"]:
                order = self.exe.cancel(symbol, pos["stop_order_id"])
                if order.get("status") == "closed":
                    fill = self.exe.fill_from_order(symbol, "sell", f"fs-sl-{pos['id']}-{pos['stop_order_seq']}", order)
                    self.exe.store_fill(fill)
                    self.finalize_exit(pos, fill, "stop_loss_exchange", pos["stop"])
                    return True
                self.db.update_position(pos["id"], stop_order_id=None)
            qty = min(qty, self.exe.free_balance(base))
            qty = float(self.trade_ex.amount_to_precision(symbol, qty))
            min_amt = ((self.trade_ex.market(symbol).get("limits") or {}).get("amount") or {}).get("min") or 0
            if qty <= 0 or qty < min_amt:
                self.log.error(f"#{pos['id']}: nothing sellable (qty={qty}); marking closed as dust")
                self.finalize_exit(pos, Fill(f"dust-{pos['id']}", "", 0.0, market_price, 0.0, 0.0),
                                   reason + "_dust", expected_price)
                return True
        cid = f"fs-x-{pos['id']}-{int(pos['exit_seq'] or 0)}"
        fill = self.exe.market(symbol, "sell", qty, expected_price, market_price, cid, {"pos_id": pos["id"]})
        if fill is None:
            self.db.update_position(pos["id"], exit_seq=int(pos["exit_seq"] or 0) + 1)
            self.log.error(f"#{pos['id']}: exit order failed; will retry next cycle")
            if not self.cfg.dry_run:
                self._place_stop(self.db.get_position(pos["id"]))
            return False
        self.finalize_exit(pos, fill, reason, expected_price)
        return True

    def finalize_exit(self, pos: Dict[str, Any], fill: Fill, reason: str, expected_price: float) -> None:
        proceeds = fill.qty * fill.avg_price - fill.fee_quote
        self.risk.adjust_cash(proceeds)
        pnl = proceeds - pos["cost_quote"]
        risk_amount = pos["qty"] * (pos["entry_price"] - pos["initial_stop"])
        r_multiple = pnl / risk_amount if risk_amount > 0 else 0.0
        slippage_bps = ((expected_price - fill.avg_price) / expected_price * 10_000) if expected_price else 0.0
        now = time.time()
        self.db.update_position(pos["id"], status="CLOSED", exit_time=now, exit_price=fill.avg_price,
                                expected_exit=expected_price, exit_fee=fill.fee_quote,
                                exit_slippage_bps=slippage_bps, exit_reason=reason, pnl=pnl,
                                pnl_pct=pnl / pos["cost_quote"], r_multiple=r_multiple)
        self.risk.on_trade_closed(pnl, now)
        self.log.info(f"CLOSED #{pos['id']} {pos['symbol']} reason={reason} exit={fill.avg_price:.4f} "
                      f"pnl={pnl:+.4f} ({r_multiple:+.2f}R) slip={slippage_bps:.1f}bps cash={self.risk.cash:.2f}")

    def flatten(self, reason: str) -> None:
        for pos in self.db.get_open_positions():
            price = self.exec_md.last_price(pos["symbol"])
            self.close_position(pos, reason, price, price)

    # ---------------- المطابقة ----------------
    def reconcile(self) -> None:
        resolved = self.exe.reconcile_unknown()
        for pos in self.db.get_open_positions():
            if self.cfg.dry_run or pos["stop_order_id"] or not pos["stop_order_seq"]:
                continue
            row = self.db.get_order(f"fs-sl-{pos['id']}-{pos['stop_order_seq']}")
            if row and row["status"] == "NEW" and row["exchange_id"]:
                self.db.update_position(pos["id"], stop_order_id=row["exchange_id"])
                self.log.info(f"reconcile: linked protective stop {row['exchange_id']} to #{pos['id']}")
        for row, order in resolved:
            note = json.loads(row["note"]) if row.get("note") else {}
            fill = OrderExecutor.fill_from_row(row)
            if row["side"] == "buy" and "bar_ts" in note:
                self.log.warning(f"reconcile: adopting filled entry {row['client_id']}")
                self.adopt_entry(row["symbol"], fill, note, expected_price=row["price"] or fill.avg_price)
            elif row["side"] == "sell" and "pos_id" in note:
                pos = self.db.get_position(int(note["pos_id"]))
                if pos and pos["status"] == "OPEN":
                    self.log.warning(f"reconcile: exit {row['client_id']} was filled; closing #{pos['id']}")
                    self.finalize_exit(pos, fill, "reconciled_exit", row["price"] or fill.avg_price)
