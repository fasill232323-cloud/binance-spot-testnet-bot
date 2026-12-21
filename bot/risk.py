"""إدارة المخاطر: حجم المركز، الحد اليومي، التبريد بعد الخسائر المتتالية، والـ Kill Switch.
كل الحالة محفوظة في SQLite حتى لا يُعاد ضبط الحدود بإعادة التشغيل."""
import math
from datetime import datetime, timezone
from typing import Any, Dict, Tuple


def utc_day(ts: float) -> str:
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


class RiskManager:
    def __init__(self, cfg, storage, log):
        self.cfg = cfg
        self.db = storage
        self.log = log
        if self.db.get_state("cash") is None:
            self.db.set_state("cash", cfg.allocated_capital)
            self.db.set_state("peak_equity", cfg.allocated_capital)
            self.db.set_state("consecutive_losses", 0)
            self.db.set_state("cooldown_until", 0.0)
            self.db.set_state("kill_switch", False)
            self.db.set_state("halted_day", "")
            self.db.set_state("uncertain_orders", False)

    # ---------- دفتر النقد ----------
    @property
    def cash(self) -> float:
        return float(self.db.get_state("cash"))

    def adjust_cash(self, delta: float) -> None:
        self.db.set_state("cash", self.cash + delta)

    # ---------- التحديث الدوري ----------
    def update(self, equity: float, now: float) -> Dict[str, Any]:
        """يُستدعى كل دورة. يرجع أحداثًا تتطلب إجراء (تسييل/إيقاف)."""
        events = {"daily_stop_triggered": False, "kill_switch_triggered": False}
        today = utc_day(now)
        if self.db.get_state("day") != today:
            self.db.set_state("day", today)
            self.db.set_state("day_start_equity", equity)
            self.log.info(f"new UTC day {today}: day_start_equity={equity:.2f}")

        peak = max(float(self.db.get_state("peak_equity")), equity)
        self.db.set_state("peak_equity", peak)

        if not self.db.get_state("kill_switch") and equity <= peak * (1 - self.cfg.max_total_drawdown_pct):
            self.db.set_state("kill_switch", True)
            events["kill_switch_triggered"] = True
            self.log.error(f"KILL SWITCH: equity {equity:.2f} <= peak {peak:.2f} * "
                           f"(1-{self.cfg.max_total_drawdown_pct})")

        day_start = float(self.db.get_state("day_start_equity"))
        if (self.db.get_state("halted_day") != today
                and equity <= day_start * (1 - self.cfg.daily_max_loss_pct)):
            self.db.set_state("halted_day", today)
            events["daily_stop_triggered"] = True
            self.log.error(f"DAILY MAX LOSS: equity {equity:.2f} <= {day_start:.2f} * "
                           f"(1-{self.cfg.daily_max_loss_pct}); no entries until next UTC day")
        return events

    def can_open(self, now: float, open_count: int) -> Tuple[bool, str]:
        if self.db.get_state("kill_switch"):
            return False, "kill_switch_active"
        if self.db.get_state("uncertain_orders"):
            return False, "uncertain_order_state_needs_reconcile"
        if self.db.get_state("halted_day") == utc_day(now):
            return False, "daily_max_loss_reached"
        cooldown_until = float(self.db.get_state("cooldown_until"))
        if now < cooldown_until:
            return False, f"cooldown_until_{datetime.fromtimestamp(cooldown_until, tz=timezone.utc):%Y-%m-%d %H:%M}Z"
        if open_count >= self.cfg.max_open_positions:
            return False, "max_open_positions"
        return True, "ok"

    def on_trade_closed(self, pnl: float, now: float) -> None:
        if pnl < 0:
            streak = int(self.db.get_state("consecutive_losses")) + 1
            if streak >= self.cfg.max_consecutive_losses:
                until = now + self.cfg.cooldown_hours * 3600
                self.db.set_state("cooldown_until", until)
                self.log.warning(f"{streak} consecutive losses -> cooldown {self.cfg.cooldown_hours}h")
                streak = 0
            self.db.set_state("consecutive_losses", streak)
        else:
            self.db.set_state("consecutive_losses", 0)

    # ---------- حجم المركز ----------
    def position_size(self, equity: float, entry: float, stop: float,
                      market: Dict[str, Any], amount_to_precision) -> Tuple[float, str]:
        risk_per_unit = entry - stop
        if risk_per_unit <= 0 or entry <= 0:
            return 0.0, "invalid_stop_distance"
        # الرسوم ذهابًا وإيابًا تُحسب ضمن المخاطرة
        effective_risk_per_unit = risk_per_unit + entry * self.cfg.fee_rate * 2
        if self.cfg.strategy == "sma_trend":
            # تخصيص ثابت لكل عملة (MAX_POSITION_PCT) بدل حجم المخاطرة: الوقف كارثي لا تشغيلي
            qty_by_risk = float("inf")
        else:
            qty_by_risk = (equity * self.cfg.risk_per_trade) / effective_risk_per_unit
        qty_by_cap = (equity * self.cfg.max_position_pct) / entry
        qty_by_cash = (self.cash * 0.98) / (entry * (1 + self.cfg.fee_rate))
        qty = max(0.0, min(qty_by_risk, qty_by_cap, qty_by_cash))
        qty = float(amount_to_precision(qty)) if qty > 0 else 0.0
        limits = market.get("limits") or {}
        min_amt = (limits.get("amount") or {}).get("min") or 0.0
        min_cost = (limits.get("cost") or {}).get("min") or 0.0
        if qty <= 0 or qty < min_amt:
            return 0.0, f"qty_below_min({qty} < {min_amt})"
        if qty * entry < min_cost * 1.05:
            return 0.0, f"notional_below_min({qty * entry:.2f} < {min_cost})"
        if not math.isfinite(qty):
            return 0.0, "non_finite_qty"
        return qty, "ok"
