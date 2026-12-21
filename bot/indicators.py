"""مؤشرات مكتوبة بـ pandas مباشرة (بلا اعتماد على pandas-ta) لتقليل مشاكل التوافق."""
import pandas as pd


def ema(series: pd.Series, period: int) -> pd.Series:
    return series.ewm(span=period, adjust=False, min_periods=period).mean()


def rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.clip(lower=0.0)
    loss = -delta.clip(upper=0.0)
    avg_gain = gain.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    avg_loss = loss.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()
    rs = avg_gain / avg_loss.replace(0.0, float("nan"))
    out = 100.0 - (100.0 / (1.0 + rs))
    out = out.where(avg_loss != 0.0, 100.0)
    return out.where(avg_gain.notna())


def atr(df: pd.DataFrame, period: int = 14) -> pd.Series:
    prev_close = df["close"].shift(1)
    tr = pd.concat([df["high"] - df["low"],
                    (df["high"] - prev_close).abs(),
                    (df["low"] - prev_close).abs()], axis=1).max(axis=1)
    return tr.ewm(alpha=1.0 / period, adjust=False, min_periods=period).mean()


def macd_hist(close: pd.Series, fast: int = 12, slow: int = 26, signal: int = 9) -> pd.Series:
    line = ema(close, fast) - ema(close, slow)
    return line - ema(line, signal)


def bb_width(close: pd.Series, period: int = 20, mult: float = 2.0) -> pd.Series:
    mid = close.rolling(period).mean()
    std = close.rolling(period).std(ddof=0)
    return (2.0 * mult * std) / mid


def add_ltf_indicators(df: pd.DataFrame, cfg) -> pd.DataFrame:
    out = df.copy()
    out["ema_fast"] = ema(out["close"], cfg.ema_fast)
    out["ema_slow"] = ema(out["close"], cfg.ema_slow)
    out["rsi"] = rsi(out["close"], cfg.rsi_period)
    out["atr"] = atr(out, cfg.atr_period)
    out["atr_pct"] = out["atr"] / out["close"]
    out["macd_hist"] = macd_hist(out["close"])
    out["bb_width"] = bb_width(out["close"], cfg.bb_period)
    out["bb_width_q"] = out["bb_width"].rolling(cfg.squeeze_lookback).quantile(cfg.squeeze_percentile)
    out["vol_ma"] = out["volume"].rolling(cfg.volume_ma).mean()
    out["prior_high"] = out["high"].shift(1).rolling(cfg.breakout_lookback).max()
    out["rsi_mr"] = rsi(out["close"], cfg.mr_rsi_period)
    out["ema_exit"] = ema(out["close"], cfg.mr_exit_ema)
    out["ema_trend"] = ema(out["close"], cfg.mr_trend_ema)
    out["sma_trend"] = out["close"].rolling(cfg.sma_period, min_periods=cfg.sma_period).mean()
    return out


def add_htf_indicators(df: pd.DataFrame, cfg) -> pd.DataFrame:
    out = df.copy()
    out["ema_fast"] = ema(out["close"], cfg.trend_ema_fast)
    out["ema_slow"] = ema(out["close"], cfg.trend_ema_slow)
    return out
