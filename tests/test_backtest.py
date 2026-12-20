import dataclasses

import numpy as np
import pandas as pd
import pytest

from backtest import engine as bt_engine
from backtest.engine import Backtester, resample_htf
from backtest.run_backtest import monte_carlo_dd, report
from bot.strategy import Signal
from config import Config

TF = 900_000


def make_cfg(**kw):
    return dataclasses.replace(Config(), symbols=["BTC/USDT"], **kw)


def flat_bars(n, price=100.0, start=1_700_000_000_000 // TF * TF):
    ts = start + np.arange(n) * TF
    return pd.DataFrame({"ts": ts, "open": price, "high": price * 1.001, "low": price * 0.999,
                         "close": price, "volume": 100.0, "quote_volume": 1e9})


def random_walk(n, seed=0):
    rng = np.random.default_rng(seed)
    regime = np.repeat(rng.choice([-1, 0, 1], size=n // 500 + 1), 500)[:n] * 0.0004
    rets = regime + rng.normal(0, 0.003, n)
    close = 100 * np.exp(np.cumsum(rets))
    open_ = np.concatenate([[100.0], close[:-1]])
    high = np.maximum(open_, close) * (1 + np.abs(rng.normal(0, 0.0015, n)))
    low = np.minimum(open_, close) * (1 - np.abs(rng.normal(0, 0.0015, n)))
    vol = 100 * (1 + np.abs(rng.normal(0, 0.5, n)))
    ts = 1_700_000_000_000 // TF * TF + np.arange(n) * TF
    return pd.DataFrame({"ts": ts, "open": open_, "high": high, "low": low, "close": close,
                         "volume": vol, "quote_volume": vol * close * 1e4})


def force_signal_at(monkeypatch, bar_index, stop_pct=0.02, tp_pct=0.04):
    def fake(ltf, htf, liq, cfg):
        if len(ltf) - 1 == bar_index:
            p = float(ltf["close"].iloc[-1])
            return Signal("BUY", ["forced"], price=p, stop=p * (1 - stop_pct), take_profit=p * (1 + tp_pct),
                          atr=p * 0.01, bar_ts=int(ltf["ts"].iloc[-1]))
        return Signal("NONE", ["x"])
    monkeypatch.setattr(bt_engine, "evaluate_entry", fake)


def test_htf_has_no_lookahead():
    cfg = make_cfg()
    bt = Backtester(cfg, {"BTC/USDT": random_walk(2000)})
    s = bt.sym["BTC/USDT"]
    ltf_close = s["ltf"]["ts"].values + TF
    htf_close = s["htf"]["ts"].values + 3_600_000
    assert s["htf_idx"][-1] >= len(htf_close) - 2  # الفهرسة تتقدم فعلًا مع الزمن
    for i, j in enumerate(s["htf_idx"]):
        if j >= 0:
            assert htf_close[j] <= ltf_close[i]
            if j + 1 < len(htf_close):
                assert htf_close[j + 1] > ltf_close[i]


def test_resample_htf_ohlc_and_timestamps():
    df = random_walk(8)  # يبدأ على حد ساعة كاملة
    df["ts"] = df["ts"] - df["ts"].iloc[0] % 3_600_000
    h = resample_htf(df, "1h")
    assert len(h) == 2
    assert h["ts"].tolist() == [int(df["ts"].iloc[0]), int(df["ts"].iloc[4])]
    assert h["high"].iloc[0] == df["high"].iloc[:4].max() and h["low"].iloc[1] == df["low"].iloc[4:].min()
    assert h["open"].iloc[0] == df["open"].iloc[0] and h["close"].iloc[1] == df["close"].iloc[7]


def test_stop_wins_when_bar_hits_stop_and_target(monkeypatch):
    df = flat_bars(300)
    df.loc[201, ["high", "low"]] = [110.0, 90.0]  # الشمعة التالية للدخول تلمس الاثنين
    force_signal_at(monkeypatch, 199)
    cfg = make_cfg()
    bt = Backtester(cfg, {"BTC/USDT": df})
    bt.sym["BTC/USDT"]["breakout"][:] = True
    res = bt.run()
    tr = res["trades"]
    assert len(tr) == 1 and tr["exit_reason"].iloc[0] == "stop_loss"
    assert tr["pnl"].iloc[0] < 0
    # الخسارة قريبة من 0.5% من رأس المال (مع العمولة والانزلاق)
    assert abs(tr["pnl"].iloc[0]) <= cfg.allocated_capital * cfg.risk_per_trade * 1.2


def test_gap_below_stop_fills_at_open(monkeypatch):
    df = flat_bars(300)
    df.loc[202, ["open", "high", "low", "close"]] = [95.0, 95.5, 94.5, 95.0]
    force_signal_at(monkeypatch, 199)
    bt = Backtester(make_cfg(), {"BTC/USDT": df})
    bt.sym["BTC/USDT"]["breakout"][:] = True
    tr = bt.run()["trades"]
    assert tr["exit_reason"].iloc[0] == "stop_loss_gap"
    assert tr["exit_price"].iloc[0] < 95.0  # الافتتاح ناقص الانزلاق، أسوأ من الوقف 98


def test_take_profit_and_entry_next_open(monkeypatch):
    df = flat_bars(300)
    df.loc[200, "open"] = 100.2  # افتتاح شمعة الدخول
    df.loc[203, ["high"]] = [105.0]
    force_signal_at(monkeypatch, 199)
    bt = Backtester(make_cfg(), {"BTC/USDT": df})
    bt.sym["BTC/USDT"]["breakout"][:] = True
    tr = bt.run()["trades"]
    assert tr["exit_reason"].iloc[0] == "take_profit" and tr["pnl"].iloc[0] > 0
    assert tr["entry_price"].iloc[0] > 100.2  # افتتاح التالية + انزلاق


def test_full_run_and_report_smoke(capsys):
    cfg = make_cfg(min_quote_volume_24h=0)
    data = {"BTC/USDT": random_walk(6000, 1), "ETH/USDT": random_walk(6000, 2)}
    res = Backtester(dataclasses.replace(cfg, symbols=list(data)), data).run()
    assert not res["equity"].empty
    report(cfg, res, 0.3)
    out = capsys.readouterr().out
    assert "IN-SAMPLE" in out and "النتيجة" in out


def test_monte_carlo_shape():
    tr = pd.DataFrame({"pnl": [5, -2.5, -2.5, 5, -2.5, 10, -2.5]})
    mc = monte_carlo_dd(tr, 1000)
    assert mc["dd_p99"] <= mc["dd_p95"] <= mc["dd_p50"] <= 0
