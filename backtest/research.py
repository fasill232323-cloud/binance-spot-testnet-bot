"""بحث منضبط: شبكة معاملات على فترة التطوير (IN-SAMPLE) فقط. فترة التحقق لا تُلمس هنا.
  python -m backtest.research --is-end 2026-01-27
بعد اختيار منطقة مستقرة (لا أفضل نقطة منفردة)، شغّل التحقق مرة واحدة:
  python -m backtest.run_backtest --start 2026-01-28 ..."""
import argparse
import dataclasses
import itertools

from backtest.engine import Backtester
from backtest.run_backtest import load_data, segment_stats
from config import Config

GRID = {"mr_rsi_entry": [5.0, 10.0, 15.0], "mr_atr_stop_mult": [2.0, 3.0], "mr_max_hold_bars": [12, 24, 48]}


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", default="BTC/USDT,ETH/USDT,SOL/USDT,BNB/USDT,XRP/USDT")
    p.add_argument("--data", default="data/history")
    p.add_argument("--start", default="2024-01-01")
    p.add_argument("--is-end", default="2026-01-27")
    a = p.parse_args()
    base = Config()
    symbols = [s.strip().upper() for s in a.symbols.split(",") if s.strip()]
    data = load_data(symbols, base.timeframe, a.data, a.start, a.is_end)
    print(f"IN-SAMPLE only {a.start} -> {a.is_end} | {base.strategy} {base.timeframe}/{base.trend_timeframe} | {symbols}")
    hdr = " ".join(f"{k.replace('mr_', ''):>14s}" for k in GRID)
    print(f"{hdr} | {'trades':>6s} {'win%':>6s} {'PF':>6s} {'expR':>7s} {'ret':>7s} {'maxDD':>7s}")
    keys = list(GRID)
    for combo in itertools.product(*GRID.values()):
        cfg = dataclasses.replace(base, symbols=symbols, **dict(zip(keys, combo)))
        res = Backtester(cfg, data).run()
        eq = res["equity"]
        st = segment_stats(res["trades"], eq, float(eq["ts"].iloc[0]), float(eq["ts"].iloc[-1]) + 1)
        vals = " ".join(f"{v:>14}" for v in combo)
        print(f"{vals} | {st.get('trades', 0):6d} {st.get('win_rate', 0) * 100:6.1f} {st.get('profit_factor', 0):6.2f} "
              f"{st.get('expectancy_R', 0):7.3f} {st['return'] * 100:6.2f}% {st['max_drawdown'] * 100:6.2f}%", flush=True)


if __name__ == "__main__":
    main()
