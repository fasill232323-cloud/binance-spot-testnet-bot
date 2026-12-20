"""تقرير التقييم: python report.py [--csv trades.csv]
يقرأ SQLite ويحسب: Win Rate, Profit Factor, Expectancy, Max Drawdown, العائد مقابل Buy & Hold, والتفصيل اليومي."""
import argparse
import csv
import json
from datetime import datetime, timezone

import pandas as pd

from config import Config
from bot.storage import Storage


def fmt_ts(ts):
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if ts else ""


def max_drawdown(series: pd.Series) -> float:
    if series.empty:
        return 0.0
    peak = series.cummax()
    return float(((series - peak) / peak).min())


def trade_stats(df: pd.DataFrame) -> dict:
    if df.empty:
        return {"trades": 0}
    wins, losses = df[df["pnl"] > 0], df[df["pnl"] <= 0]
    gross_win, gross_loss = wins["pnl"].sum(), -losses["pnl"].sum()
    return {
        "trades": len(df),
        "win_rate": len(wins) / len(df),
        "profit_factor": (gross_win / gross_loss) if gross_loss > 0 else float("inf"),
        "expectancy_quote": df["pnl"].mean(),
        "expectancy_R": df["r_multiple"].mean(),
        "avg_win": wins["pnl"].mean() if len(wins) else 0.0,
        "avg_loss": losses["pnl"].mean() if len(losses) else 0.0,
        "net_pnl": df["pnl"].sum(),
        "fees_total": (df["entry_fee"] + df["exit_fee"]).sum(),
        "avg_entry_slip_bps": df["entry_slippage_bps"].mean(),
        "avg_exit_slip_bps": df["exit_slippage_bps"].mean(),
        "avg_hold_hours": ((df["exit_time"] - df["entry_time"]) / 3600).mean(),
        "max_consecutive_losses": int((df["pnl"] <= 0).astype(int).groupby((df["pnl"] > 0).cumsum()).sum().max()),
        "exit_reasons": df["exit_reason"].value_counts().to_dict(),
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--csv", default="")
    args = parser.parse_args()
    cfg = Config()
    db = Storage(cfg.db_path)
    trades = pd.DataFrame(db.get_closed_positions())
    snaps = pd.DataFrame(db.get_equity_snapshots())

    print("=" * 70)
    print(f"Capital: {cfg.allocated_capital:.2f}   Mode rows: "
          f"{trades['mode'].value_counts().to_dict() if not trades.empty else {}}")
    stats = trade_stats(trades)
    for k, v in stats.items():
        print(f"{k:24s} {v:.4f}" if isinstance(v, float) else f"{k:24s} {v}")

    if not snaps.empty:
        eq = snaps["equity"]
        total_ret = eq.iloc[-1] / cfg.allocated_capital - 1
        print(f"{'equity_last':24s} {eq.iloc[-1]:.2f}")
        print(f"{'total_return':24s} {total_ret:.4%}")
        print(f"{'max_drawdown':24s} {max_drawdown(eq):.4%}")
        first, last = json.loads(snaps["prices"].iloc[0]), json.loads(snaps["prices"].iloc[-1])
        bh = [last[s] / first[s] - 1 for s in first if s in last and first[s]]
        bh_ret = sum(bh) / len(bh) if bh else 0.0
        bh_curve = snaps["prices"].apply(lambda p: sum(json.loads(p)[s] / first[s] for s in first) / len(first))
        print(f"{'buy_hold_return(eqw)':24s} {bh_ret:.4%}")
        print(f"{'buy_hold_max_dd':24s} {max_drawdown(bh_curve):.4%}")
        print(f"{'exposure_time':24s} {(snaps['open_positions'] > 0).mean():.2%}")
        snaps["day"] = pd.to_datetime(snaps["ts"], unit="s", utc=True).dt.strftime("%Y-%m-%d")
        print("\nDaily:")
        print(f"{'day':12s} {'start':>10s} {'end':>10s} {'ret':>8s} {'intraday_dd':>12s} {'trades':>7s}")
        if not trades.empty:
            trades["day"] = pd.to_datetime(trades["exit_time"], unit="s", utc=True).dt.strftime("%Y-%m-%d")
        for day, g in snaps.groupby("day"):
            n = int((trades["day"] == day).sum()) if not trades.empty else 0
            print(f"{day:12s} {g['equity'].iloc[0]:10.2f} {g['equity'].iloc[-1]:10.2f} "
                  f"{g['equity'].iloc[-1] / g['equity'].iloc[0] - 1:8.3%} {max_drawdown(g['equity']):12.3%} {n:7d}")

    if args.csv and not trades.empty:
        cols = ["id", "symbol", "mode", "entry_time", "entry_price", "signal_price", "qty", "initial_stop",
                "take_profit", "exit_time", "exit_price", "expected_exit", "exit_reason", "entry_fee", "exit_fee",
                "entry_slippage_bps", "exit_slippage_bps", "pnl", "pnl_pct", "r_multiple"]
        with open(args.csv, "w", newline="", encoding="utf-8") as fh:
            w = csv.writer(fh)
            w.writerow(cols)
            for _, r in trades.iterrows():
                w.writerow([fmt_ts(r[c]) if c in ("entry_time", "exit_time") else r[c] for c in cols])
        print(f"\nCSV written: {args.csv}")


if __name__ == "__main__":
    main()
