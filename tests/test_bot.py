import dataclasses
import math
import logging
import time

import ccxt
import pandas as pd
import pytest

from bot import engine as engine_mod
from bot import execution as execution_mod
from bot.engine import Engine
from bot.execution import ExecutionUncertain, OrderExecutor
from bot.indicators import add_htf_indicators, add_ltf_indicators, rsi
from bot.risk import RiskManager
from bot.storage import Storage
from bot.strategy import Signal, evaluate_entry
from config import Config
from tests.fakes import FakeExchange, make_trend_pullback_breakout

LOG = logging.getLogger("test")
GOOD_LIQ = {"spread_bps": 2.0, "quote_volume_24h": 5e8, "bid_depth_quote": 1e6, "ask_depth_quote": 1e6,
            "bid": 99.99, "ask": 100.01}


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(execution_mod.time, "sleep", lambda s: None)


def make_cfg(tmp_path, **kw):
    base = dict(api_key="k", api_secret="s", dry_run=True, symbols=["BTC/USDT"],
                db_path=str(tmp_path / "t.sqlite3"), log_dir=str(tmp_path / "logs"))
    base.update(kw)
    return dataclasses.replace(Config(), **base)


def frames(cfg, seed=2):
    cols = ["ts", "open", "high", "low", "close", "volume"]
    ltf = pd.DataFrame(make_trend_pullback_breakout(400, 900_000, seed=seed), columns=cols)
    htf = pd.DataFrame(make_trend_pullback_breakout(300, 3_600_000, seed=2, trend=0.002, pull=0, rec=0),
                       columns=cols)
    return add_ltf_indicators(ltf, cfg), add_htf_indicators(htf, cfg)


# ---------------- المؤشرات والاستراتيجية ----------------
def test_rsi_bounds():
    s = pd.Series(range(1, 200), dtype=float)
    r = rsi(s, 14).dropna()
    assert ((r >= 0) & (r <= 100)).all()


def test_strategy_buy_on_uptrend_breakout(tmp_path):
    cfg = make_cfg(tmp_path)
    ltf, htf = frames(cfg)
    sig = evaluate_entry(ltf, htf, GOOD_LIQ, cfg)
    assert sig.action == "BUY", sig.reasons
    assert sig.stop < sig.price < sig.take_profit
    assert abs((sig.take_profit - sig.price) / (sig.price - sig.stop) - cfg.reward_risk) < 1e-9


def test_strategy_no_entry_without_breakout(tmp_path):
    cfg = make_cfg(tmp_path)
    ltf, htf = frames(cfg)
    ltf = ltf.iloc[:-3].reset_index(drop=True)  # قبل اكتمال الارتداد
    assert evaluate_entry(ltf, htf, GOOD_LIQ, cfg).action == "NONE"


def test_strategy_blocks_wide_spread_and_thin_book(tmp_path):
    cfg = make_cfg(tmp_path)
    ltf, htf = frames(cfg)
    bad = dict(GOOD_LIQ, spread_bps=25.0, ask_depth_quote=10.0)
    sig = evaluate_entry(ltf, htf, bad, cfg)
    assert sig.action == "NONE"
    assert any(r.startswith("spread_too_wide") for r in sig.reasons)
    assert "thin_order_book" in sig.reasons


def test_strategy_blocks_downtrend(tmp_path):
    cfg = make_cfg(tmp_path)
    ltf, htf = frames(cfg)
    htf = htf.iloc[::-1].reset_index(drop=True)  # عكس الاتجاه
    htf = add_htf_indicators(htf[["ts", "open", "high", "low", "close", "volume"]], cfg)
    sig = evaluate_entry(ltf, htf, GOOD_LIQ, cfg)
    assert sig.action == "NONE" and "htf_not_uptrend" in sig.reasons


# ---------------- المخاطر ----------------
def test_position_size_respects_risk(tmp_path):
    cfg = make_cfg(tmp_path, max_position_pct=1.0)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    market = {"limits": {"amount": {"min": 0.0001}, "cost": {"min": 5}}}
    qty, why = rm.position_size(1000.0, 100.0, 98.0, market, lambda q: f"{math.floor(q * 1e5) / 1e5:.5f}")
    assert why == "ok"
    loss_at_stop = qty * 2.0 + qty * 100 * cfg.fee_rate * 2
    assert loss_at_stop <= 1000.0 * cfg.risk_per_trade + 1e-6


def test_position_size_cap(tmp_path):
    cfg = make_cfg(tmp_path, max_position_pct=0.1)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    market = {"limits": {"amount": {"min": 0.0001}, "cost": {"min": 5}}}
    qty, _ = rm.position_size(1000.0, 100.0, 99.9, market, lambda q: f"{math.floor(q * 1e5) / 1e5:.5f}")
    assert qty * 100.0 <= 100.0 + 1e-9


def test_daily_stop_and_reset_next_day(tmp_path):
    cfg = make_cfg(tmp_path)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    day1 = 1_766_000_000.0
    rm.update(1000.0, day1)
    ev = rm.update(979.0, day1 + 60)
    assert ev["daily_stop_triggered"]
    assert rm.can_open(day1 + 120, 0) == (False, "daily_max_loss_reached")
    rm.update(979.0, day1 + 86400)
    assert rm.can_open(day1 + 86400, 0)[0]


def test_consecutive_losses_cooldown(tmp_path):
    cfg = make_cfg(tmp_path)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    now = time.time()
    for _ in range(cfg.max_consecutive_losses):
        rm.on_trade_closed(-1.0, now)
    ok, why = rm.can_open(now + 60, 0)
    assert not ok and why.startswith("cooldown_until")
    assert rm.can_open(now + cfg.cooldown_hours * 3600 + 1, 0)[0]


def test_kill_switch(tmp_path):
    cfg = make_cfg(tmp_path)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    now = time.time()
    rm.update(1000.0, now)
    ev = rm.update(939.0, now + 1)
    assert ev["kill_switch_triggered"]
    assert rm.can_open(now + 2, 0) == (False, "kill_switch_active")


# ---------------- منع تكرار الأوامر ----------------
def live_executor(tmp_path):
    cfg = make_cfg(tmp_path, dry_run=False)
    ex = FakeExchange()
    db = Storage(cfg.db_path)
    return OrderExecutor(ex, cfg, db, LOG), ex, db


def test_same_client_id_never_sent_twice(tmp_path):
    exe, ex, _ = live_executor(tmp_path)
    f1 = exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-1")
    f2 = exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-1")
    assert len(ex.create_calls) == 1 and f1.qty == f2.qty


def test_timeout_but_order_landed_is_not_resent(tmp_path):
    exe, ex, db = live_executor(tmp_path)
    ex.fail_next_create, ex.land_on_failure = ccxt.RequestTimeout("timeout"), True
    fill = exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-2")
    assert fill is not None and len(ex.create_calls) == 1 and len(ex.orders) == 1
    assert db.get_order("fs-b-BTC-2")["status"] == "FILLED"


def test_timeout_not_landed_is_rejected_not_resent(tmp_path):
    exe, ex, db = live_executor(tmp_path)
    ex.fail_next_create, ex.land_on_failure = ccxt.NetworkError("reset"), False
    assert exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-3") is None
    assert len(ex.create_calls) == 1 and not ex.orders
    assert db.get_order("fs-b-BTC-3")["status"] == "REJECTED"


def test_rate_limit_retries_same_id_once_filled(tmp_path):
    exe, ex, _ = live_executor(tmp_path)
    ex.fail_next_create = ccxt.RateLimitExceeded("429")
    fill = exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-4")
    assert fill is not None and len(ex.orders) == 1
    assert {c[5]["newClientOrderId"] for c in ex.create_calls} == {"fs-b-BTC-4"}


def test_unknown_state_blocks_entries(tmp_path):
    exe, ex, db = live_executor(tmp_path)
    ex.fail_next_create = ccxt.RequestTimeout("timeout")
    ex.fetch_order = lambda *a, **k: (_ for _ in ()).throw(ccxt.NetworkError("down"))
    with pytest.raises(ExecutionUncertain):
        exe.market("BTC/USDT", "buy", 0.01, 100, 100, "fs-b-BTC-5")
    assert db.get_state("uncertain_orders") is True


# ---------------- المحرك (نهاية إلى نهاية) ----------------
def force_buy(monkeypatch, price=100.0):
    def fake_eval(ltf, htf, liq, cfg):
        return Signal("BUY", ["forced"], price=price, stop=price * 0.98, take_profit=price * 1.04,
                      atr=price * 0.0133, bar_ts=int(ltf["ts"].iloc[-1]))
    monkeypatch.setattr(engine_mod, "evaluate_entry", fake_eval)
    monkeypatch.setattr(engine_mod, "exit_signal", lambda ltf, cfg: None)


def test_engine_dry_run_entry_then_stop(tmp_path, monkeypatch):
    force_buy(monkeypatch)
    cfg = make_cfg(tmp_path)
    ex = FakeExchange()
    eng = Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex)
    eng.startup()
    eng.cycle(time.time())
    assert len(eng.db.get_open_positions()) == 1 and not ex.create_calls  # DRY_RUN: لا أوامر حقيقية
    ex.price = 97.5
    eng.cycle(time.time())
    closed = eng.db.get_closed_positions()
    assert len(closed) == 1 and closed[0]["exit_reason"] == "stop_loss"
    assert closed[0]["pnl"] < 0
    assert abs(closed[0]["pnl"]) <= cfg.allocated_capital * cfg.risk_per_trade * 1.6  # يشمل فجوة السعر
    assert eng.db.get_state("consecutive_losses") == 1


def test_engine_dry_run_breakeven_then_take_profit(tmp_path, monkeypatch):
    force_buy(monkeypatch)
    cfg = make_cfg(tmp_path)
    ex = FakeExchange()
    eng = Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex)
    eng.startup()
    eng.cycle(time.time())
    ex.price = 102.2
    eng.cycle(time.time())
    pos = eng.db.get_open_positions()[0]
    assert pos["stop"] >= pos["entry_price"]
    ex.price = 104.5
    eng.cycle(time.time())
    closed = eng.db.get_closed_positions()
    assert closed[0]["exit_reason"] == "take_profit" and closed[0]["pnl"] > 0


def test_engine_testnet_places_exchange_stop_and_detects_fill(tmp_path, monkeypatch):
    force_buy(monkeypatch)
    cfg = make_cfg(tmp_path, dry_run=False)
    ex = FakeExchange()
    eng = Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex)
    eng.startup()
    eng.cycle(time.time())
    pos = eng.db.get_open_positions()[0]
    assert pos["stop_order_id"] is not None
    stop_order = ex.orders[pos["stop_order_id"]]
    assert stop_order["type"] == "STOP_LOSS_LIMIT" and stop_order["side"] == "sell"
    ex.price = 97.9
    ex.trigger_stops()
    eng.cycle(time.time())
    closed = eng.db.get_closed_positions()
    assert len(closed) == 1 and closed[0]["exit_reason"] == "stop_loss_exchange"
    assert sum(1 for c in ex.create_calls if c[2] == "sell" and c[1] == "market") == 0  # لا بيع مزدوج


def test_engine_flatten_on_daily_stop(tmp_path, monkeypatch):
    force_buy(monkeypatch)
    cfg = make_cfg(tmp_path, max_position_pct=1.0, risk_per_trade=0.01, daily_max_loss_pct=0.005)
    ex = FakeExchange()
    eng = Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex)
    eng.startup()
    eng.cycle(time.time())
    ex.price = 98.6  # فوق الوقف لكن الخسارة اليومية > 0.5%
    eng.cycle(time.time())
    closed = eng.db.get_closed_positions()
    assert closed and closed[0]["exit_reason"] == "daily_max_loss"
    assert eng.risk.can_open(time.time(), 0) == (False, "daily_max_loss_reached")


def test_run_once_persists_state_between_runs(tmp_path, monkeypatch):
    force_buy(monkeypatch)
    cfg = make_cfg(tmp_path)
    ex = FakeExchange()
    assert Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex).run_once() == 0
    eng2 = Engine(cfg, LOG, trading_exchange=ex, data_exchange=ex)  # تشغيل لاحق: قاعدة البيانات نفسها
    assert len(eng2.db.get_open_positions()) == 1
    ex.price = 97.5
    assert eng2.run_once() == 0
    closed = Storage(cfg.db_path).get_closed_positions()
    assert len(closed) == 1 and closed[0]["exit_reason"] == "stop_loss"
