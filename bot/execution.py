"""تنفيذ الأوامر مع منع التكرار (Idempotency):
- كل أمر له clientOrderId حتمي يُسجَّل في SQLite (PENDING) قبل الإرسال.
- 429/418 (Rate limit): المنصة رفضت الطلب => إعادة المحاولة بنفس المعرّف بعد انتظار.
- انقطاع/مهلة: لا إعادة إرسال عمياء أبدًا؛ نستعلم بالمعرّف. إن تعذّر الحسم => UNKNOWN
  ويُمنع أي دخول جديد حتى تتم المطابقة (reconcile)."""
import json
import time
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Tuple

import ccxt

from .exchange import call_with_retry


class ExecutionUncertain(Exception):
    pass


@dataclass
class Fill:
    client_id: str
    order_id: str
    qty: float          # الكمية المنفذة (base)
    avg_price: float
    fee_quote: float    # العمولة المحتسبة بعملة التسعير (الأكبر بين المُبلَّغ والمفترض)
    fee_base: float     # جزء العمولة المخصوم من العملة الأساسية (يقلل الكمية المملوكة)


class OrderExecutor:
    def __init__(self, exchange, cfg, storage, log):
        self.ex = exchange
        self.cfg = cfg
        self.db = storage
        self.log = log

    # ================= واجهة عامة =================
    def market(self, symbol: str, side: str, qty: float, expected_price: float, market_price: float,
               client_id: str, note: Optional[Dict[str, Any]] = None) -> Optional[Fill]:
        existing = self.db.get_order(client_id)
        if existing:
            if existing["status"] == "FILLED":
                self.log.warning(f"order {client_id} already FILLED; reusing stored fill (no resend)")
                return self.fill_from_row(existing)
            if existing["status"] in ("REJECTED", "CANCELED"):
                return None
            if existing["status"] in ("PENDING", "NEW", "UNKNOWN") and not self.cfg.dry_run:
                state, order = self._lookup(symbol, client_id)
                if state == "found":
                    return self._finish_market(symbol, side, client_id, order)
                if state == "unknown":
                    self._mark_unknown(client_id)
                    raise ExecutionUncertain(client_id)
                # not_found => آمن للإرسال بنفس المعرّف
        self.db.insert_order_intent(client_id, symbol, side, "market", qty, expected_price)
        if note:
            self.db.update_order(client_id, note=json.dumps(note))
        if self.cfg.dry_run:
            return self._simulate_market(symbol, side, qty, market_price, client_id)
        order = self._submit(symbol, side, "market", qty, None, {}, client_id)
        if order is None:
            return None
        return self._finish_market(symbol, side, client_id, order)

    def place_stop_loss(self, symbol: str, qty: float, stop_price: float, client_id: str,
                        note: Optional[Dict[str, Any]] = None) -> Optional[str]:
        """أمر STOP_LOSS_LIMIT على المنصة لحماية المركز حتى لو توقف البوت (وضع Testnet فقط)."""
        if self.cfg.dry_run:
            return None
        existing = self.db.get_order(client_id)
        if existing and existing["status"] in ("NEW", "FILLED") and existing["exchange_id"]:
            return existing["exchange_id"]
        stop_p = float(self.ex.price_to_precision(symbol, stop_price))
        limit_p = float(self.ex.price_to_precision(symbol, stop_price * (1 - self.cfg.stop_limit_offset_pct)))
        amount = float(self.ex.amount_to_precision(symbol, qty))
        self.db.insert_order_intent(client_id, symbol, "sell", "stop_loss_limit", amount, limit_p)
        if note:
            self.db.update_order(client_id, note=json.dumps(note))
        order = self._submit(symbol, "sell", "STOP_LOSS_LIMIT", amount, limit_p,
                             {"stopPrice": stop_p, "timeInForce": "GTC"}, client_id)
        if order is None:
            return None
        self.db.update_order(client_id, status="NEW", exchange_id=str(order.get("id")))
        self.log.info(f"protective stop placed {symbol} qty={amount} stop={stop_p} limit={limit_p} id={order.get('id')}")
        return str(order.get("id"))

    def fetch_order(self, symbol: str, order_id: str) -> Dict[str, Any]:
        return call_with_retry(self.ex.fetch_order, order_id, symbol, log=self.log)

    def cancel(self, symbol: str, order_id: str) -> Dict[str, Any]:
        """يلغي ثم يرجع الحالة النهائية الفعلية (قد يكون نُفّذ قبل الإلغاء)."""
        try:
            call_with_retry(self.ex.cancel_order, order_id, symbol, log=self.log)
        except ccxt.OrderNotFound:
            pass
        except ccxt.InvalidOrder as exc:
            self.log.warning(f"cancel {order_id}: {exc}")
        return self.fetch_order(symbol, order_id)

    def free_balance(self, asset: str) -> float:
        bal = call_with_retry(self.ex.fetch_balance, log=self.log)
        return float((bal.get(asset) or {}).get("free") or 0.0)

    def reconcile_unknown(self) -> List[Tuple[Dict[str, Any], Dict[str, Any]]]:
        """يحسم الأوامر UNKNOWN/PENDING العالقة. يرجع الأوامر التي ثبت تنفيذها ليتبناها المحرك."""
        resolved: List[Tuple[Dict[str, Any], Dict[str, Any]]] = []
        if self.cfg.dry_run:
            return resolved
        for row in self.db.orders_with_status(["UNKNOWN", "PENDING"]):
            state, order = self._lookup(row["symbol"], row["client_id"])
            age = time.time() - row["created_at"]
            if state == "found":
                status = order.get("status")
                if status == "closed" or (status == "canceled" and float(order.get("filled") or 0) > 0):
                    fill = self.fill_from_order(row["symbol"], row["side"], row["client_id"], order)
                    self.store_fill(fill)
                    resolved.append((self.db.get_order(row["client_id"]), order))
                elif status == "open":
                    self.db.update_order(row["client_id"], status="NEW", exchange_id=str(order.get("id")))
                else:
                    self.db.update_order(row["client_id"], status="CANCELED", exchange_id=str(order.get("id")))
            elif state == "not_found" and age > 120:
                self.db.update_order(row["client_id"], status="REJECTED", note="reconcile_not_found")
        still = self.db.orders_with_status(["UNKNOWN", "PENDING"])
        self.db.set_state("uncertain_orders", bool(still))
        if not still:
            self.log.info("reconcile: no uncertain orders remain")
        return resolved

    # ================= داخلي =================
    def _submit(self, symbol, side, otype, qty, price, params, client_id) -> Optional[Dict[str, Any]]:
        full_params = dict(params)
        full_params["newClientOrderId"] = client_id
        for attempt in range(1, self.cfg.max_order_attempts + 1):
            try:
                order = self.ex.create_order(symbol, otype, side, qty, price, full_params)
                self.db.update_order(client_id, status="NEW", exchange_id=str(order.get("id")))
                return order
            except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
                delay = min(60, 5 * (2 ** attempt))
                self.log.warning(f"rate limited on {client_id} (attempt {attempt}): {exc}; sleep {delay}s")
                time.sleep(delay)
                continue  # 429/418 => لم يُقبل الطلب؛ إعادة بنفس المعرّف آمنة
            except ccxt.DuplicateOrderId:
                state, order = self._lookup(symbol, client_id)
                if state == "found":
                    return order
                self._mark_unknown(client_id)
                raise ExecutionUncertain(client_id)
            except ccxt.InsufficientFunds as exc:
                self.db.update_order(client_id, status="REJECTED", note=f"insufficient_funds: {exc}"[:500])
                self.log.error(f"REJECTED {client_id}: insufficient funds: {exc}")
                return None
            except ccxt.InvalidOrder as exc:
                self.db.update_order(client_id, status="REJECTED", note=f"invalid: {exc}"[:500])
                self.log.error(f"REJECTED {client_id}: {exc}")
                return None
            except ccxt.AuthenticationError:
                self.db.update_order(client_id, status="REJECTED", note="auth_error")
                raise
            except ccxt.NetworkError as exc:
                # نتيجة غامضة: ربما وصل الأمر. لا نعيد الإرسال، بل نستعلم.
                self.log.warning(f"network error on submit {client_id}: {type(exc).__name__}: {exc}; querying")
                return self._resolve_ambiguous(symbol, client_id)
            except ccxt.ExchangeError as exc:
                self.db.update_order(client_id, status="REJECTED", note=f"exchange_error: {exc}"[:500])
                self.log.error(f"REJECTED {client_id}: {exc}")
                return None
        self.db.update_order(client_id, status="REJECTED", note="rate_limit_attempts_exhausted")
        self.log.error(f"REJECTED {client_id}: rate-limit attempts exhausted")
        return None

    def _resolve_ambiguous(self, symbol: str, client_id: str) -> Optional[Dict[str, Any]]:
        not_found_count = 0
        for i in range(5):
            time.sleep(2 * (i + 1))
            state, order = self._lookup(symbol, client_id)
            if state == "found":
                self.db.update_order(client_id, status="NEW", exchange_id=str(order.get("id")))
                return order
            if state == "not_found":
                not_found_count += 1
                if not_found_count >= 2:
                    self.db.update_order(client_id, status="REJECTED", note="ambiguous_then_not_found")
                    self.log.warning(f"{client_id}: confirmed not on exchange after network error; not resent")
                    return None
        self._mark_unknown(client_id)
        raise ExecutionUncertain(client_id)

    def _lookup(self, symbol: str, client_id: str) -> Tuple[str, Optional[Dict[str, Any]]]:
        try:
            order = self.ex.fetch_order("", symbol, {"origClientOrderId": client_id})
            return "found", order
        except ccxt.OrderNotFound:
            return "not_found", None
        except (ccxt.NetworkError, ccxt.ExchangeError) as exc:
            self.log.warning(f"lookup {client_id} failed: {type(exc).__name__}: {exc}")
            return "unknown", None

    def _mark_unknown(self, client_id: str) -> None:
        self.db.update_order(client_id, status="UNKNOWN")
        self.db.set_state("uncertain_orders", True)
        self.log.error(f"order {client_id} state UNKNOWN -> new entries blocked until reconcile")

    def _finish_market(self, symbol, side, client_id, order) -> Optional[Fill]:
        deadline = time.time() + self.cfg.order_fill_timeout_s
        while order.get("status") not in ("closed", "canceled", "expired", "rejected") and time.time() < deadline:
            time.sleep(1)
            order = self.fetch_order(symbol, str(order["id"]))
        if order.get("status") == "open":
            order = self.cancel(symbol, str(order["id"]))
        if float(order.get("filled") or 0) <= 0:
            self.db.update_order(client_id, status="CANCELED", exchange_id=str(order.get("id")))
            self.log.error(f"market order {client_id} not filled (status={order.get('status')})")
            return None
        fill = self.fill_from_order(symbol, side, client_id, order)
        self.store_fill(fill)
        return fill

    def fill_from_order(self, symbol, side, client_id, order) -> Fill:
        base, quote = symbol.split("/")
        filled = float(order.get("filled") or 0)
        avg = order.get("average")
        if not avg:
            cost = float(order.get("cost") or 0)
            avg = cost / filled if filled else float(order.get("price") or 0)
        avg = float(avg)
        reported_quote, fee_base = 0.0, 0.0
        fees = order.get("fees") or ([order["fee"]] if order.get("fee") else [])
        for f in fees:
            if not f or f.get("cost") is None:
                continue
            cur, cost = f.get("currency"), float(f["cost"])
            if cur == quote:
                reported_quote += cost
            elif cur == base:
                fee_base += cost
                reported_quote += cost * avg
        assumed = filled * avg * self.cfg.fee_rate
        return Fill(client_id, str(order.get("id")), filled, avg, max(reported_quote, assumed), fee_base)

    def _simulate_market(self, symbol, side, qty, market_price, client_id) -> Fill:
        slip = self.cfg.dry_run_slippage_bps / 10_000.0
        price = market_price * (1 + slip) if side == "buy" else market_price * (1 - slip)
        fill = Fill(client_id, f"dry-{client_id}", qty, price, qty * price * self.cfg.fee_rate, 0.0)
        self.store_fill(fill)
        return fill

    def store_fill(self, fill: Fill) -> None:
        self.db.update_order(fill.client_id, status="FILLED", exchange_id=fill.order_id, filled=fill.qty,
                             avg_price=fill.avg_price, fee_quote=fill.fee_quote)

    @staticmethod
    def fill_from_row(row: Dict[str, Any]) -> Fill:
        return Fill(row["client_id"], row["exchange_id"] or "", float(row["filled"] or 0),
                    float(row["avg_price"] or 0), float(row["fee_quote"] or 0), 0.0)
