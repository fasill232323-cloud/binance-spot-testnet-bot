"""بحث على الإطار اليومي: استراتيجيات قليلة الصفقات بمعاملات ثابتة مختارة مسبقًا (لا تحسين على البيانات).
التنفيذ متحفظ: الإشارة عند إغلاق اليوم، التنفيذ عند افتتاح اليوم التالي، عمولة + انزلاق لكل جانب.
  python -m backtest.daily_research --is-end 2023-12-31            # فترة التطوير فقط
  python -m backtest.daily_research --is-end 2023-12-31 --oos      # + فترة التحقق (مرة واحدة)
"""
import argparse
from typing import Dict

import numpy as np
import pandas as pd

from backtest.fetch_history import history_path

COINS = ["BTC/USDT", "ETH/USDT", "SOL/USDT", "BNB/USDT", "XRP/USDT"]


def load(folder: str) -> Dict[str, pd.DataFrame]:
    out = {}
    for s in COINS:
        df = pd.read_csv(history_path(folder, s, "1d"))
        df.index = pd.to_datetime(df["ts"], unit="ms", utc=True).dt.normalize()
        out[s] = df
    return out


def panel(data, col):
    return pd.DataFrame({s: d[col] for s, d in data.items()}).sort_index()


# ---------------- الاستراتيجيات: ترجع أوزانًا مقررة عند الإغلاق ----------------
def w_sma_trend(data, n=200):
    close = panel(data, "close")
    sig = (close > close.rolling(n).mean()).astype(float)
    return sig / len(COINS)


def w_donchian(data, entry=20, exit_=10):
    close, high, low = panel(data, "close"), panel(data, "high"), panel(data, "low")
    up = close > high.shift(1).rolling(entry).max()
    dn = close < low.shift(1).rolling(exit_).min()
    pos = pd.DataFrame(np.nan, index=close.index, columns=close.columns)
    pos[up] = 1.0
    pos[dn] = 0.0
    pos = pos.ffill().fillna(0.0)
    return pos / len(COINS)


def w_rotation(data, lookback=90, trend=100, top=2):
    """أسبوعيًا: أقوى عملتين بعائد 90 يومًا موجب وفوق متوسط 100 يوم، 50% لكل واحدة، والباقي USDT."""
    close = panel(data, "close")
    mom = close / close.shift(lookback) - 1
    ok = (mom > 0) & (close > close.rolling(trend).mean())
    w = pd.DataFrame(0.0, index=close.index, columns=close.columns)
    current = pd.Series(0.0, index=close.columns)
    for t in close.index:
        if t.dayofweek == 6:  # إغلاق الأحد -> تنفيذ افتتاح الاثنين
            cand = mom.loc[t][ok.loc[t]].dropna().sort_values(ascending=False).head(top)
            current = pd.Series(0.0, index=close.columns)
            current[cand.index] = 1.0 / top
        w.loc[t] = current
    return w


def w_buy_hold(data):
    close = panel(data, "close")
    return close.notna().astype(float) / len(COINS)


STRATS = {"A_sma200_trend": w_sma_trend, "B_donchian_20_10": w_donchian,
          "C_rotation_top2": w_rotation, "BuyHold_equal": w_buy_hold}


# ---------------- المحاكاة ----------------
def simulate(data, weights: pd.DataFrame, cost: float):
    open_ = panel(data, "open")
    ret_oo = (open_.shift(-1) / open_ - 1).fillna(0.0)       # عائد اليوم t إذا اشتريت عند افتتاحه
    held = weights.shift(1).fillna(0.0)                       # قرار إغلاق t-1 يُنفّذ عند افتتاح t
    turnover = held.diff().abs().fillna(held.abs())
    port = (held * ret_oo).sum(axis=1) - cost * turnover.sum(axis=1)
    # الصفقات: من الدخول إلى الخروج لكل عملة
    trades = []
    for s in held.columns:
        h = held[s].values
        r = ret_oo[s].values
        i, n = 0, len(h)
        while i < n:
            if h[i] > 0 and (i == 0 or h[i - 1] == 0):
                j, growth = i, 1.0
                while j < n and h[j] > 0:
                    growth *= 1 + r[j]
                    j += 1
                trades.append({"symbol": s, "entry": held.index[i], "exit": held.index[min(j, n - 1)],
                               "ret": growth * (1 - cost) ** 2 - 1, "days": j - i})
                i = j
            else:
                i += 1
    return port, pd.DataFrame(trades), held


def metrics(port: pd.Series, trades: pd.DataFrame, held: pd.DataFrame, t0, t1) -> dict:
    r = port[(port.index >= t0) & (port.index <= t1)]
    eq = (1 + r).cumprod()
    years = max(len(r) / 365.0, 1e-9)
    dd = float((eq / eq.cummax() - 1).min()) if len(eq) else 0.0
    tr = trades[(trades["exit"] >= t0) & (trades["exit"] <= t1)] if not trades.empty else trades
    wins, losses = (tr[tr["ret"] > 0], tr[tr["ret"] <= 0]) if not tr.empty else (tr, tr)
    gl = -losses["ret"].sum() if not tr.empty else 0.0
    return {
        "total_return": float(eq.iloc[-1] - 1) if len(eq) else 0.0,
        "CAGR": float(eq.iloc[-1] ** (1 / years) - 1) if len(eq) else 0.0,
        "max_drawdown": dd,
        "sharpe": float(r.mean() / r.std() * np.sqrt(365)) if r.std() > 0 else 0.0,
        "exposure": float((held.loc[r.index].sum(axis=1) > 0).mean()) if len(r) else 0.0,
        "trades": int(len(tr)),
        "win_rate": float(len(wins) / len(tr)) if len(tr) else 0.0,
        "profit_factor": float(wins["ret"].sum() / gl) if gl > 0 else float("inf"),
        "avg_trade": float(tr["ret"].mean()) if len(tr) else 0.0,
    }


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--data", default="data/history")
    p.add_argument("--is-start", default="2020-07-20")
    p.add_argument("--is-end", default="2023-12-31")
    p.add_argument("--oos", action="store_true", help="اعرض فترة التحقق (استخدمها مرة واحدة)")
    p.add_argument("--fee", type=float, default=0.001)
    p.add_argument("--slippage-bps", type=float, default=5.0)
    a = p.parse_args()
    cost = a.fee + a.slippage_bps / 10_000
    data = load(a.data)
    last = max(d.index[-1] for d in data.values())
    segs = [("IN-SAMPLE", pd.Timestamp(a.is_start, tz="UTC"), pd.Timestamp(a.is_end, tz="UTC"))]
    if a.oos:
        segs.append(("OUT-OF-SAMPLE", pd.Timestamp(a.is_end, tz="UTC") + pd.Timedelta(days=1), last))
    keys = ["total_return", "CAGR", "max_drawdown", "sharpe", "exposure", "trades", "win_rate",
            "profit_factor", "avg_trade"]
    for name, t0, t1 in segs:
        print(f"\n=== {name} {t0.date()} -> {t1.date()} | cost/side {cost:.4f} ===")
        print(f"{'strategy':20s} " + " ".join(f"{k[:12]:>12s}" for k in keys))
        for sname, fn in STRATS.items():
            port, trades, held = simulate(data, fn(data), cost)
            m = metrics(port, trades, held, t0, t1)
            row = " ".join(f"{m[k]:>12d}" if isinstance(m[k], int) else f"{m[k]:>12.3f}" for k in keys)
            print(f"{sname:20s} {row}")


if __name__ == "__main__":
    main()
