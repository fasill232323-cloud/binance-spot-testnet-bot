"""تشغيل الاختبار التاريخي وطباعة الحكم.
  python -m backtest.run_backtest                         # كل البيانات في data/history
  python -m backtest.run_backtest --oos 0.3 --csv bt_trades.csv
  python -m backtest.run_backtest --sweep                 # حساسية المعاملات (IS مقابل OOS)
"""
import argparse
import dataclasses
import itertools
import os
import time
from typing import Dict

import numpy as np
import pandas as pd

from backtest.engine import Backtester
from backtest.fetch_history import history_path
from config import Config
from report import max_drawdown, trade_stats

KEYS = ["trades", "win_rate", "profit_factor", "expectancy_R", "net_pnl", "fees_total", "avg_hold_hours",
        "max_consecutive_losses"]


def load_data(symbols, timeframe, folder, start=None, end=None) -> Dict[str, pd.DataFrame]:
    data = {}
    for s in symbols:
        path = history_path(folder, s, timeframe)
        if not os.path.exists(path):
            raise FileNotFoundError(f"{path} غير موجود. شغّل أولًا: python -m backtest.fetch_history")
        df = pd.read_csv(path)
        if start:
            df = df[df["ts"] >= pd.Timestamp(start, tz="UTC").value // 10 ** 6]
        if end:
            df = df[df["ts"] < (pd.Timestamp(end, tz="UTC") + pd.Timedelta(days=1)).value // 10 ** 6]
        data[s] = df.reset_index(drop=True)
    return data


def segment_stats(trades: pd.DataFrame, equity: pd.DataFrame, t0: float, t1: float) -> dict:
    tr = trades[(trades["exit_time"] >= t0) & (trades["exit_time"] < t1)] if not trades.empty else trades
    eq = equity[(equity["ts"] >= t0) & (equity["ts"] < t1)]["equity"]
    st = trade_stats(tr.reset_index(drop=True)) if not tr.empty else {"trades": 0}
    st["max_drawdown"] = max_drawdown(eq.reset_index(drop=True))
    st["return"] = float(eq.iloc[-1] / eq.iloc[0] - 1) if len(eq) > 1 else 0.0
    return st


def buy_hold(equity: pd.DataFrame, t0: float, t1: float) -> dict:
    seg = equity[(equity["ts"] >= t0) & (equity["ts"] < t1)]
    if len(seg) < 2:
        return {"return": 0.0, "max_drawdown": 0.0}
    first = seg["prices"].iloc[0]
    curve = seg["prices"].apply(lambda p: np.mean([p[s] / first[s] for s in first if s in p]))
    return {"return": float(curve.iloc[-1] - 1), "max_drawdown": max_drawdown(curve.reset_index(drop=True))}


def daily_sharpe(equity: pd.DataFrame) -> float:
    s = equity.set_index(pd.to_datetime(equity["ts"], unit="s", utc=True))["equity"].resample("1D").last().dropna()
    r = s.pct_change().dropna()
    return float(r.mean() / r.std() * np.sqrt(365)) if len(r) > 2 and r.std() > 0 else 0.0


def monte_carlo_dd(trades: pd.DataFrame, capital: float, runs: int = 2000, seed: int = 7) -> dict:
    if len(trades) < 5:
        return {"dd_p50": 0.0, "dd_p95": 0.0, "dd_p99": 0.0}
    rng = np.random.default_rng(seed)
    pnl = trades["pnl"].values
    dds = []
    for _ in range(runs):
        curve = capital + np.cumsum(rng.permutation(pnl))
        curve = np.concatenate([[capital], curve])
        peak = np.maximum.accumulate(curve)
        dds.append(((curve - peak) / peak).min())
    dds = np.array(dds)
    return {"dd_p50": float(np.percentile(dds, 50)), "dd_p95": float(np.percentile(dds, 5)),
            "dd_p99": float(np.percentile(dds, 1))}


def fmt(v):
    if isinstance(v, float):
        return "inf" if v == float("inf") else f"{v:.4f}"
    return str(v)


def verdict(is_st: dict, oos_st: dict, mc: dict, cfg) -> list:
    msgs, ok = [], True
    if is_st.get("trades", 0) + oos_st.get("trades", 0) < 100:
        msgs.append("أقل من 100 صفقة: العينة غير كافية للحكم -> وسّع الفترة أو الرموز.")
        ok = False
    for name, st in (("IS", is_st), ("OOS", oos_st)):
        pf, ex = st.get("profit_factor", 0.0), st.get("expectancy_R", 0.0)
        if st.get("trades", 0) == 0:
            msgs.append(f"{name}: لا صفقات.")
            ok = False
        elif pf < 1.2 or ex <= 0:
            msgs.append(f"{name}: PF={fmt(pf)} Expectancy={fmt(ex)}R دون العتبة (PF>=1.2 و Expectancy>0).")
            ok = False
    if oos_st.get("trades", 0) and is_st.get("profit_factor", 0) not in (0, float("inf")):
        if oos_st.get("profit_factor", 0) < 0.7 * is_st["profit_factor"]:
            msgs.append("تدهور واضح خارج العينة (OOS PF < 70% من IS): علامة Overfitting أو تغير نظام السوق.")
            ok = False
    if mc["dd_p95"] < -cfg.max_total_drawdown_pct:
        msgs.append(f"Monte Carlo: تراجع 95% = {mc['dd_p95']:.2%} يتجاوز حد Kill Switch ({cfg.max_total_drawdown_pct:.0%}).")
        ok = False
    msgs.insert(0, "النتيجة: مقبولة مبدئيًا للانتقال لتجربة Testnet" if ok else "النتيجة: غير مقبولة بالمعاملات الحالية")
    return msgs


def run_once(cfg, data, spread_bps, slippage_bps):
    return Backtester(cfg, data, assumed_spread_bps=spread_bps, slippage_bps=slippage_bps).run()


def report(cfg, res, oos_frac: float) -> tuple:
    trades, equity = res["trades"], res["equity"]
    t_start, t_end = float(equity["ts"].iloc[0]), float(equity["ts"].iloc[-1]) + 1
    t_split = t_start + (t_end - t_start) * (1 - oos_frac)
    full = segment_stats(trades, equity, t_start, t_end)
    is_st = segment_stats(trades, equity, t_start, t_split)
    oos_st = segment_stats(trades, equity, t_split, t_end)
    bh_full, bh_oos = buy_hold(equity, t_start, t_end), buy_hold(equity, t_split, t_end)
    mc = monte_carlo_dd(trades, cfg.allocated_capital)
    d = lambda ts: pd.Timestamp(ts, unit="s", tz="UTC").strftime("%Y-%m-%d")
    print("=" * 78)
    print(f"Period {d(t_start)} -> {d(t_end)} | IS until {d(t_split)} | OOS {oos_frac:.0%} | "
          f"kill_switch={res['kill_switch']}")
    print(f"{'metric':24s} {'FULL':>12s} {'IN-SAMPLE':>12s} {'OUT-SAMPLE':>12s}")
    for k in KEYS + ["return", "max_drawdown"]:
        print(f"{k:24s} {fmt(full.get(k, 0)):>12s} {fmt(is_st.get(k, 0)):>12s} {fmt(oos_st.get(k, 0)):>12s}")
    print(f"{'buy_hold_return':24s} {fmt(bh_full['return']):>12s} {'':>12s} {fmt(bh_oos['return']):>12s}")
    print(f"{'buy_hold_max_dd':24s} {fmt(bh_full['max_drawdown']):>12s} {'':>12s} {fmt(bh_oos['max_drawdown']):>12s}")
    print(f"{'daily_sharpe(ann.)':24s} {fmt(daily_sharpe(equity)):>12s}")
    print(f"{'exposure_time':24s} {fmt(float((equity['open_positions'] > 0).mean())):>12s}")
    print(f"MonteCarlo DD: median {mc['dd_p50']:.2%} | 95% {mc['dd_p95']:.2%} | 99% {mc['dd_p99']:.2%}")
    if not trades.empty:
        print("Exit reasons:", trades["exit_reason"].value_counts().to_dict())
        print("Per symbol:")
        for s, g in trades.groupby("symbol"):
            st = trade_stats(g.reset_index(drop=True))
            print(f"  {s:10s} trades={st['trades']:4d} PF={fmt(st['profit_factor'])} "
                  f"exp={fmt(st['expectancy_R'])}R net={fmt(st['net_pnl'])}")
        print("Monthly (net pnl / trades):")
        m = trades.assign(month=pd.to_datetime(trades["exit_time"], unit="s", utc=True).dt.strftime("%Y-%m"))
        for month, g in m.groupby("month"):
            print(f"  {month}  {g['pnl'].sum():+9.2f}  {len(g):3d}")
    print("-" * 78)
    for line in verdict(is_st, oos_st, mc, cfg):
        print(line)
    return is_st, oos_st


def sweep(cfg, data, spread_bps, slippage_bps, oos_frac):
    grid = {"atr_stop_mult": [1.2, 1.5, 2.0], "reward_risk": [1.5, 2.0, 3.0]}
    print("\nSensitivity (اختر المنطقة المستقرة لا القمة الوحيدة):")
    print(f"{'atr_stop':>8s} {'rr':>5s} | {'IS_tr':>5s} {'IS_PF':>7s} {'IS_R':>7s} | {'OOS_tr':>6s} {'OOS_PF':>7s} {'OOS_R':>7s} {'KS':>3s}")
    for a, r in itertools.product(grid["atr_stop_mult"], grid["reward_risk"]):
        c = dataclasses.replace(cfg, atr_stop_mult=a, reward_risk=r)
        res = run_once(c, data, spread_bps, slippage_bps)
        eq, tr = res["equity"], res["trades"]
        t0, t1 = float(eq["ts"].iloc[0]), float(eq["ts"].iloc[-1]) + 1
        ts = t0 + (t1 - t0) * (1 - oos_frac)
        i_s, o_s = segment_stats(tr, eq, t0, ts), segment_stats(tr, eq, ts, t1)
        print(f"{a:8.1f} {r:5.1f} | {i_s.get('trades', 0):5d} {fmt(i_s.get('profit_factor', 0)):>7s} "
              f"{fmt(i_s.get('expectancy_R', 0)):>7s} | {o_s.get('trades', 0):6d} "
              f"{fmt(o_s.get('profit_factor', 0)):>7s} {fmt(o_s.get('expectancy_R', 0)):>7s} "
              f"{'Y' if res['kill_switch'] else '-':>3s}")


def main() -> None:
    cfg = Config()
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", default=",".join(cfg.symbols))
    p.add_argument("--data", default="data/history")
    p.add_argument("--start", default=None)
    p.add_argument("--end", default=None)
    p.add_argument("--oos", type=float, default=0.3, help="نسبة الفترة الأخيرة خارج العينة")
    p.add_argument("--spread-bps", type=float, default=2.0)
    p.add_argument("--slippage-bps", type=float, default=None, help="افتراضيًا DRY_RUN_SLIPPAGE_BPS")
    p.add_argument("--csv", default="")
    p.add_argument("--sweep", action="store_true")
    a = p.parse_args()
    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    data = load_data(symbols, cfg.timeframe, a.data, a.start, a.end)
    t = time.time()
    res = run_once(cfg, data, a.spread_bps, a.slippage_bps)
    print(f"(simulated {sum(len(d) for d in data.values())} bars in {time.time() - t:.1f}s)")
    report(cfg, res, a.oos)
    if a.csv and not res["trades"].empty:
        res["trades"].to_csv(a.csv, index=False)
        print(f"trades CSV -> {a.csv}")
    if a.sweep:
        sweep(cfg, data, a.spread_bps, a.slippage_bps, a.oos)


if __name__ == "__main__":
    main()
