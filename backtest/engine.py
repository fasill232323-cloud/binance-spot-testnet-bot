"""محاكي تاريخي يعيد استخدام نفس كود البوت الحي:
- bot.indicators / bot.strategy.evaluate_entry  (نفس شروط الدخول حرفيًا)
- bot.risk.RiskManager                          (نفس حجم المركز والحد اليومي والتبريد والـ Kill Switch)

افتراضات تنفيذ متحفظة (أسوأ قليلًا من الحي عمدًا):
- الإشارة عند إغلاق الشمعة، والدخول عند افتتاح الشمعة التالية + انزلاق + عمولة.
- إذا لمست الشمعة الوقف والهدف معًا => نفترض أن الوقف ضُرب أولًا.
- فجوة تحت الوقف => التنفيذ عند الافتتاح (أسوأ من الوقف).
- نقل الوقف للتعادل يسري من الشمعة التالية لا من نفس الشمعة.
- الإطار الأعلى (1h) يُبنى من شموع 15m، ولا تُستخدم شمعة ساعة إلا بعد اكتمالها (لا نظر للمستقبل).
قيود: لا يوجد دفتر أوامر تاريخي؛ السبريد ثابت مفترض والعمق يُعتبر كافيًا، والسيولة تُقاس بحجم 24 ساعة."""
import logging
from dataclasses import dataclass
from typing import Dict, List, Optional

import numpy as np
import pandas as pd

from bot.indicators import add_htf_indicators, add_ltf_indicators
from bot.risk import RiskManager
from bot.storage import Storage
from bot.strategy import evaluate_entry, exit_signal

_SILENT = logging.getLogger("backtest.silent")
_SILENT.addHandler(logging.NullHandler())
_SILENT.propagate = False


@dataclass
class _Pos:
    symbol: str
    entry_idx: int
    entry_time: float
    signal_price: float
    entry_price: float
    qty: float
    cost: float
    entry_fee: float
    entry_slip_bps: float
    initial_stop: float
    stop: float
    take_profit: float
    pending_exit: Optional[str] = None


@dataclass
class _Pending:
    symbol: str
    signal_price: float
    stop: float
    take_profit: float


def resample_htf(ltf: pd.DataFrame, rule: str) -> pd.DataFrame:
    idx = pd.to_datetime(ltf["ts"], unit="ms", utc=True)
    g = ltf.set_index(idx).resample(rule, label="left", closed="left")
    out = pd.DataFrame({"open": g["open"].first(), "high": g["high"].max(), "low": g["low"].min(),
                        "close": g["close"].last(), "volume": g["volume"].sum()}).dropna()
    out["ts"] = out.index.as_unit("ms").asi8.astype("int64")
    return out.reset_index(drop=True)[["ts", "open", "high", "low", "close", "volume"]]


class Backtester:
    def __init__(self, cfg, data: Dict[str, pd.DataFrame], assumed_spread_bps: float = 2.0,
                 slippage_bps: Optional[float] = None):
        self.cfg = cfg
        self.slip = (cfg.dry_run_slippage_bps if slippage_bps is None else slippage_bps) / 10_000.0
        self.spread_bps = assumed_spread_bps
        self.tf_ms = int(pd.Timedelta(cfg.timeframe).total_seconds() * 1000)
        htf_ms = int(pd.Timedelta(cfg.trend_timeframe).total_seconds() * 1000)
        bars_24h = int(86_400_000 / self.tf_ms)
        self.sym = {}
        for symbol, raw in data.items():
            raw = raw.sort_values("ts").reset_index(drop=True)
            ltf = add_ltf_indicators(raw[["ts", "open", "high", "low", "close", "volume"]], cfg)
            qv = raw["quote_volume"] if "quote_volume" in raw else raw["volume"] * raw["close"]
            ltf["qv24"] = qv.rolling(bars_24h, min_periods=bars_24h).sum().values
            htf = add_htf_indicators(resample_htf(raw, cfg.trend_timeframe.replace("m", "min")), cfg)
            # آخر شمعة ساعة مكتملة عند إغلاق كل شمعة 15m
            ltf_close = ltf["ts"].values + self.tf_ms
            htf_close = htf["ts"].values + htf_ms
            htf_idx = np.searchsorted(htf_close, ltf_close, side="right") - 1
            self.sym[symbol] = {"ltf": ltf, "htf": htf, "htf_idx": htf_idx,
                                "pos_by_ts": {int(t): i for i, t in enumerate(ltf["ts"].values)},
                                "breakout": self._prefilter(ltf)}
        self.timeline = sorted(set().union(*[set(s["pos_by_ts"]) for s in self.sym.values()]))

    def _prefilter(self, ltf: pd.DataFrame) -> np.ndarray:
        """شرط لازم رخيص لكل استراتيجية؛ يتخطى الحساب المكلف دون تغيير النتيجة."""
        if self.cfg.strategy == "sma_trend":
            return (ltf["close"] > ltf["sma_trend"]).to_numpy(copy=True)
        if self.cfg.strategy == "meanrev":
            return (ltf["rsi_mr"] < self.cfg.mr_rsi_entry).to_numpy(copy=True)
        return (ltf["close"] > ltf["prior_high"]).to_numpy(copy=True)

    def run(self) -> Dict[str, pd.DataFrame]:
        cfg = self.cfg
        risk = RiskManager(cfg, Storage(":memory:"), _SILENT)
        positions: Dict[str, _Pos] = {}
        pending: Dict[str, _Pending] = {}
        trades: List[dict] = []
        equity_rows: List[tuple] = []
        last_close: Dict[str, float] = {}
        halted = False

        def close(pos: _Pos, raw_price: float, reason: str, expected: float, when: float) -> None:
            fill = raw_price * (1 - self.slip)
            fee = pos.qty * fill * cfg.fee_rate
            proceeds = pos.qty * fill - fee
            risk.adjust_cash(proceeds)
            pnl = proceeds - pos.cost
            risk_amt = pos.qty * (pos.entry_price - pos.initial_stop)
            trades.append({
                "symbol": pos.symbol, "mode": "BACKTEST", "entry_time": pos.entry_time / 1000,
                "exit_time": when / 1000, "signal_price": pos.signal_price, "entry_price": pos.entry_price,
                "exit_price": fill, "expected_exit": expected, "qty": pos.qty, "initial_stop": pos.initial_stop,
                "take_profit": pos.take_profit, "exit_reason": reason, "entry_fee": pos.entry_fee,
                "exit_fee": fee, "entry_slippage_bps": pos.entry_slip_bps,
                "exit_slippage_bps": (expected - fill) / expected * 10_000 if expected else 0.0,
                "pnl": pnl, "pnl_pct": pnl / pos.cost, "r_multiple": pnl / risk_amt if risk_amt > 0 else 0.0})
            risk.on_trade_closed(pnl, when / 1000)
            del positions[pos.symbol]

        for ts in self.timeline:
            close_time = ts + self.tf_ms
            rows = {}
            for symbol, s in self.sym.items():
                i = s["pos_by_ts"].get(ts)
                if i is not None:
                    rows[symbol] = (i, s["ltf"].iloc[i])

            # A) تنفيذ دخول معلّق عند الافتتاح
            for symbol, pend in list(pending.items()):
                del pending[symbol]
                if symbol not in rows or halted:
                    continue
                i, bar = rows[symbol]
                open_p = float(bar["open"])
                if open_p <= pend.stop or open_p > pend.signal_price * (1 + cfg.max_entry_deviation_bps / 10_000):
                    continue
                equity = risk.cash + sum(p.qty * last_close.get(p.symbol, p.entry_price) for p in positions.values())
                market = {"limits": {"amount": {"min": 0.0}, "cost": {"min": 5.0}}}
                qty, _ = risk.position_size(equity, open_p, pend.stop, market, lambda q: float(f"{q:.8f}"))
                if qty <= 0:
                    continue
                fill = open_p * (1 + self.slip)
                fee = qty * fill * cfg.fee_rate
                cost = qty * fill + fee
                risk.adjust_cash(-cost)
                positions[symbol] = _Pos(symbol, i, ts, pend.signal_price, fill, qty, cost, fee,
                                         (fill - open_p) / open_p * 10_000, pend.stop, pend.stop, pend.take_profit)

            # B) إدارة المراكز على بيانات هذه الشمعة
            for symbol, pos in list(positions.items()):
                if symbol not in rows:
                    continue
                i, bar = rows[symbol]
                o, h, l, c = (float(bar[k]) for k in ("open", "high", "low", "close"))
                if pos.pending_exit:
                    close(pos, o, pos.pending_exit, o, ts)
                    continue
                if o <= pos.stop:
                    close(pos, o, "stop_loss_gap" if pos.stop < pos.entry_price else "breakeven_stop", pos.stop, ts)
                    continue
                if l <= pos.stop:
                    close(pos, pos.stop, "stop_loss" if pos.stop < pos.entry_price else "breakeven_stop",
                          pos.stop, close_time)
                    continue
                if h >= pos.take_profit:
                    px = max(o, pos.take_profit)
                    close(pos, px, "take_profit", pos.take_profit, close_time)
                    continue
                if i - pos.entry_idx + 1 >= cfg.hold_bars:
                    close(pos, c, "time_stop", c, close_time)
                    continue
                r_unit = pos.entry_price - pos.initial_stop
                breakeven = pos.entry_price * (1 + 2 * cfg.fee_rate)
                if (cfg.use_breakeven and pos.stop < breakeven
                        and h >= pos.entry_price + cfg.breakeven_at_r * r_unit):
                    pos.stop = breakeven
                reason = exit_signal(self.sym[symbol]["ltf"].iloc[i: i + 1], cfg)
                if reason:
                    pos.pending_exit = reason

            for symbol, (i, bar) in rows.items():
                last_close[symbol] = float(bar["close"])

            # C) فحص المخاطر عند الإغلاق
            equity = risk.cash + sum(p.qty * last_close[p.symbol] for p in positions.values())
            events = risk.update(equity, close_time / 1000)
            if events["kill_switch_triggered"]:
                for pos in list(positions.values()):
                    close(pos, last_close[pos.symbol], "kill_switch", last_close[pos.symbol], close_time)
                halted = True
            elif events["daily_stop_triggered"] and cfg.flatten_on_daily_stop:
                for pos in list(positions.values()):
                    close(pos, last_close[pos.symbol], "daily_max_loss", last_close[pos.symbol], close_time)
            equity = risk.cash + sum(p.qty * last_close[p.symbol] for p in positions.values())
            equity_rows.append((close_time / 1000, equity, len(positions), dict(last_close)))
            if halted:
                continue

            # D) إشارات جديدة عند الإغلاق (للتنفيذ عند افتتاح الشمعة التالية)
            for symbol, (i, bar) in rows.items():
                s = self.sym[symbol]
                if symbol in positions or symbol in pending or not s["breakout"][i]:
                    continue  # الاختراق شرط لازم؛ نتخطى الحساب المكلف مبكرًا دون تغيير النتيجة
                ok, _ = risk.can_open(close_time / 1000, len(positions) + len(pending))
                if not ok:
                    continue
                j = int(s["htf_idx"][i])
                if j < 0:
                    continue
                liq = {"spread_bps": self.spread_bps,
                       "quote_volume_24h": float(bar["qv24"]) if pd.notna(bar["qv24"]) else 0.0,
                       "bid_depth_quote": float("inf"), "ask_depth_quote": float("inf"), "bid": 0.0, "ask": 0.0}
                sig = evaluate_entry(s["ltf"].iloc[: i + 1], s["htf"].iloc[: j + 1], liq, cfg)
                if sig.action == "BUY":
                    pending[symbol] = _Pending(symbol, sig.price, sig.stop, sig.take_profit)

        # إغلاق ما تبقى في نهاية الفترة
        end_ts = self.timeline[-1] + self.tf_ms if self.timeline else 0
        for pos in list(positions.values()):
            close(pos, last_close[pos.symbol], "end_of_data", last_close[pos.symbol], end_ts)
        equity_df = pd.DataFrame(equity_rows, columns=["ts", "equity", "open_positions", "prices"])
        return {"trades": pd.DataFrame(trades), "equity": equity_df,
                "kill_switch": bool(risk.db.get_state("kill_switch"))}
