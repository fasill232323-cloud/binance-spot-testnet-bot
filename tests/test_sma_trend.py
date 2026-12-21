"""استراتيجية sma_trend اليومية + حواجز الحساب الحقيقي."""
import dataclasses
import logging

import numpy as np
import pandas as pd
import pytest

from bot.exchange import build_trading_exchange
from bot.indicators import add_ltf_indicators
from bot.risk import RiskManager
from bot.storage import Storage
from bot.strategy import evaluate_entry, exit_signal
from config import LIVE_CONFIRM_PHRASE, MAX_LIVE_CAPITAL_USDT, Config

LOG = logging.getLogger("test")
LIQ = {"spread_bps": 1.0, "quote_volume_24h": 5e8, "bid_depth_quote": 1e6, "ask_depth_quote": 1e6,
       "bid": 0.0, "ask": 0.0}


def cfg_(tmp_path, **kw):
    base = dict(strategy="sma_trend", timeframe="1d", trend_timeframe="1w", dry_run=True,
                symbols=["BTC/USDT", "ETH/USDT"], max_position_pct=0.5, sma_period=200,
                db_path=str(tmp_path / "t.sqlite3"), log_dir=str(tmp_path / "logs"))
    base.update(kw)
    return dataclasses.replace(Config(), **base)


def daily(closes):
    n = len(closes)
    c = np.asarray(closes, dtype=float)
    return pd.DataFrame({"ts": np.arange(n) * 86_400_000, "open": c, "high": c * 1.01, "low": c * 0.99,
                         "close": c, "volume": np.full(n, 1000.0)})


def test_buy_above_sma_and_exit_below(tmp_path):
    cfg = cfg_(tmp_path)
    up = add_ltf_indicators(daily(np.linspace(100, 200, 260)), cfg)
    sig = evaluate_entry(up, up, LIQ, cfg)
    assert sig.action == "BUY"
    assert sig.stop == pytest.approx(sig.price * (1 - cfg.sma_stop_pct))
    assert sig.take_profit > sig.price * 100
    assert exit_signal(up, cfg) is None

    down = add_ltf_indicators(daily(list(np.linspace(100, 200, 250)) + [120.0] * 10), cfg)
    assert evaluate_entry(down, down, LIQ, cfg).action == "NONE"
    assert exit_signal(down, cfg) == "sma_exit"


def test_insufficient_history(tmp_path):
    cfg = cfg_(tmp_path)
    short = add_ltf_indicators(daily(np.linspace(100, 200, 150)), cfg)
    assert evaluate_entry(short, short, LIQ, cfg).reasons == ["insufficient_history"]


def test_allocation_sizing_ignores_wide_stop(tmp_path):
    cfg = cfg_(tmp_path, allocated_capital=26.0)
    rm = RiskManager(cfg, Storage(cfg.db_path), LOG)
    market = {"limits": {"amount": {"min": 0.00001}, "cost": {"min": 5}}}
    qty, why = rm.position_size(26.0, 100.0, 65.0, market, lambda q: f"{q:.5f}")
    assert why == "ok"
    assert qty * 100.0 == pytest.approx(13.0, rel=1e-3)   # نصف رأس المال لكل عملة


def test_no_breakeven_and_no_time_stop(tmp_path):
    cfg = cfg_(tmp_path)
    assert not cfg.use_breakeven
    assert cfg.hold_bars > 10 ** 6


def test_live_requires_explicit_confirmation(tmp_path):
    cfg = cfg_(tmp_path, use_testnet=False, dry_run=False, api_key="k", api_secret="s",
               allocated_capital=26.0, live_confirm="")
    with pytest.raises(ValueError):
        cfg.validate()
    dataclasses.replace(cfg, live_confirm=LIVE_CONFIRM_PHRASE).validate()


def test_live_capital_hard_cap(tmp_path):
    cfg = cfg_(tmp_path, use_testnet=False, dry_run=False, api_key="k", api_secret="s",
               live_confirm=LIVE_CONFIRM_PHRASE, allocated_capital=MAX_LIVE_CAPITAL_USDT + 1)
    with pytest.raises(ValueError):
        cfg.validate()


def test_live_keys_are_separate_from_testnet(monkeypatch):
    monkeypatch.setenv("BINANCE_TESTNET_API_KEY", "testkey")
    monkeypatch.setenv("BINANCE_API_KEY", "livekey")
    monkeypatch.setenv("USE_TESTNET", "true")
    assert Config().api_key == "testkey"
    monkeypatch.setenv("USE_TESTNET", "false")
    assert Config().api_key == "livekey"


def test_sandbox_only_on_testnet(tmp_path):
    test_ex = build_trading_exchange(cfg_(tmp_path, use_testnet=True))
    live_ex = build_trading_exchange(cfg_(tmp_path, use_testnet=False))
    assert "testnet" in str(test_ex.urls["api"]["public"])
    assert "testnet" not in str(live_ex.urls["api"]["public"])
