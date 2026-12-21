"""استراتيجية: اتجاه على الإطار الأعلى + زخم/اختراق على الإطار الأدنى + فلاتر تذبذب وسيولة.
Long-only (Spot). كل الشروط تُقيَّم على شموع مغلقة فقط."""
from dataclasses import dataclass, field
from typing import Dict, List, Optional

import pandas as pd


@dataclass
class Signal:
    action: str                      # BUY | NONE
    reasons: List[str] = field(default_factory=list)
    price: float = 0.0
    stop: float = 0.0
    take_profit: float = 0.0
    atr: float = 0.0
    bar_ts: int = 0


def _min_bars(cfg) -> int:
    return max(cfg.ema_slow, cfg.squeeze_lookback + cfg.bb_period, cfg.volume_ma, cfg.mr_trend_ema, 60) + 5


def _liquidity_blocks(liq: Dict[str, float], cfg) -> List[str]:
    blocks = []
    if liq["spread_bps"] > cfg.max_spread_bps:
        blocks.append(f"spread_too_wide({liq['spread_bps']:.1f}bps)")
    if liq["quote_volume_24h"] < cfg.min_quote_volume_24h:
        blocks.append("low_24h_volume")
    if liq["ask_depth_quote"] < cfg.min_book_depth_quote or liq["bid_depth_quote"] < cfg.min_book_depth_quote:
        blocks.append("thin_order_book")
    return blocks


def evaluate_entry(ltf: pd.DataFrame, htf: pd.DataFrame, liq: Dict[str, float], cfg) -> Signal:
    if cfg.strategy == "sma_trend":
        return evaluate_sma_trend(ltf, htf, liq, cfg)
    if cfg.strategy == "meanrev":
        return evaluate_meanrev(ltf, htf, liq, cfg)
    return evaluate_breakout(ltf, htf, liq, cfg)


def evaluate_sma_trend(ltf: pd.DataFrame, htf: pd.DataFrame, liq: Dict[str, float], cfg) -> Signal:
    """يومي: الشراء ما دام الإغلاق فوق متوسط sma_period. الخروج بإشارة الإغلاق تحته (exit_signal).
    الوقف هنا كارثي فقط (sma_stop_pct) لحماية المركز من انهيار مفاجئ أثناء غياب البوت."""
    if len(ltf) < cfg.sma_period + 2:
        return Signal("NONE", ["insufficient_history"])
    row = ltf.iloc[-1]
    if pd.isna(row["sma_trend"]):
        return Signal("NONE", ["nan_sma_trend"])
    blocks: List[str] = []
    if not row["close"] > row["sma_trend"]:
        blocks.append("below_sma")
    blocks += _liquidity_blocks(liq, cfg)
    if blocks:
        return Signal("NONE", blocks, bar_ts=int(row["ts"]))
    price = float(row["close"])
    atr_v = float(row["atr"]) if pd.notna(row["atr"]) else 0.0
    return Signal("BUY", ["close_above_sma"], price=price, stop=price * (1 - cfg.sma_stop_pct),
                  take_profit=price * 1000.0, atr=atr_v, bar_ts=int(row["ts"]))


def evaluate_meanrev(ltf: pd.DataFrame, htf: pd.DataFrame, liq: Dict[str, float], cfg) -> Signal:
    """شراء تصحيح قصير (RSI(2) منخفض جدًا) بشرط أن الاتجاه صاعد على الإطارين."""
    if len(ltf) < _min_bars(cfg) or len(htf) < cfg.trend_ema_slow + cfg.trend_slope_bars + 5:
        return Signal("NONE", ["insufficient_history"])
    row = ltf.iloc[-1]
    h, h_prev = htf.iloc[-1], htf.iloc[-1 - cfg.trend_slope_bars]
    for col in ("rsi_mr", "ema_trend", "atr", "atr_pct"):
        if pd.isna(row[col]):
            return Signal("NONE", [f"nan_{col}"])
    blocks: List[str] = []
    if not (h["close"] > h["ema_slow"] and h["ema_slow"] > h_prev["ema_slow"]):
        blocks.append("htf_not_uptrend")
    if not row["close"] > row["ema_trend"]:
        blocks.append("below_ltf_trend_ema")
    if not row["rsi_mr"] < cfg.mr_rsi_entry:
        blocks.append(f"no_oversold_pullback({row['rsi_mr']:.1f})")
    if not (cfg.min_atr_pct <= row["atr_pct"] <= cfg.max_atr_pct):
        blocks.append(f"atr_pct_out_of_range({row['atr_pct']:.4f})")
    blocks += _liquidity_blocks(liq, cfg)
    if blocks:
        return Signal("NONE", blocks, bar_ts=int(row["ts"]))
    price = float(row["close"])
    risk_per_unit = cfg.mr_atr_stop_mult * float(row["atr"])
    return Signal("BUY", ["uptrend+oversold_pullback"], price=price, stop=price - risk_per_unit,
                  take_profit=price + cfg.mr_take_profit_r * risk_per_unit, atr=float(row["atr"]),
                  bar_ts=int(row["ts"]))


def evaluate_breakout(ltf: pd.DataFrame, htf: pd.DataFrame, liq: Dict[str, float], cfg) -> Signal:
    if len(ltf) < _min_bars(cfg) or len(htf) < cfg.trend_ema_slow + cfg.trend_slope_bars + 5:
        return Signal("NONE", ["insufficient_history"])

    row = ltf.iloc[-1]
    h, h_prev = htf.iloc[-1], htf.iloc[-1 - cfg.trend_slope_bars]
    blocks: List[str] = []

    # 1) فلتر الاتجاه (الإطار الأعلى)
    if not (h["close"] > h["ema_slow"] and h["ema_fast"] > h["ema_slow"]):
        blocks.append("htf_not_uptrend")
    if not h["ema_slow"] > h_prev["ema_slow"]:
        blocks.append("htf_ema_slope_down")

    # 2) الزخم (الإطار الأدنى)
    if not (row["ema_fast"] > row["ema_slow"] and row["close"] > row["ema_fast"]):
        blocks.append("ltf_no_momentum_alignment")
    if not (cfg.rsi_min <= row["rsi"] <= cfg.rsi_max):
        blocks.append(f"rsi_out_of_band({row['rsi']:.1f})")
    if not row["macd_hist"] > 0:
        blocks.append("macd_hist_negative")

    # 3) المُطلِق: اختراق قمة آخر N شموع بحجم مقبول، دون مطاردة سعر ممتد
    if not row["close"] > row["prior_high"]:
        blocks.append("no_breakout")
    if not row["volume"] >= row["vol_ma"] * cfg.min_volume_ratio:
        blocks.append("weak_volume")
    if (row["close"] - row["ema_fast"]) > cfg.max_extension_atr * row["atr"]:
        blocks.append("overextended")

    # 4) نظام التذبذب: لا تداول في الانضغاط الضيق ولا في الفوضى العالية
    if not (cfg.min_atr_pct <= row["atr_pct"] <= cfg.max_atr_pct):
        blocks.append(f"atr_pct_out_of_range({row['atr_pct']:.4f})")
    if row["bb_width"] <= row["bb_width_q"]:
        blocks.append("volatility_squeeze")

    # 5) السيولة والسبريد
    blocks += _liquidity_blocks(liq, cfg)

    for col in ("ema_fast", "ema_slow", "rsi", "atr", "macd_hist", "bb_width_q", "vol_ma", "prior_high"):
        if pd.isna(row[col]):
            return Signal("NONE", [f"nan_{col}"])

    if blocks:
        return Signal("NONE", blocks, bar_ts=int(row["ts"]))

    price = float(row["close"])
    risk_per_unit = cfg.atr_stop_mult * float(row["atr"])
    return Signal("BUY", ["trend+momentum+breakout"], price=price, stop=price - risk_per_unit,
                  take_profit=price + cfg.reward_risk * risk_per_unit, atr=float(row["atr"]),
                  bar_ts=int(row["ts"]))


def exit_signal(ltf: pd.DataFrame, cfg) -> Optional[str]:
    """خروج بالإشارة عند إغلاق الشمعة (يُنفَّذ فورًا في الحي، وعند افتتاح التالية في المحاكاة)."""
    row = ltf.iloc[-1]
    if cfg.strategy == "sma_trend":
        if pd.notna(row["sma_trend"]) and row["close"] < row["sma_trend"]:
            return "sma_exit"
        return None
    if cfg.strategy == "meanrev":
        if pd.notna(row["rsi_mr"]) and row["rsi_mr"] > cfg.mr_rsi_exit:
            return "mr_exit_rsi"
        if pd.notna(row["ema_exit"]) and row["close"] > row["ema_exit"]:
            return "mr_exit_ema"
        return None
    if pd.notna(row["ema_slow"]) and row["close"] < row["ema_slow"]:
        return "trend_exit"
    return None
