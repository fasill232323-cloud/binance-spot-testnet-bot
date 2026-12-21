"""تحميل الإعدادات من .env مع قيم افتراضية آمنة والتحقق منها."""
import os
from dataclasses import dataclass, field
from typing import List

from dotenv import load_dotenv

load_dotenv()


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None or value.strip() == "":
        return default
    return value.strip().lower() in ("1", "true", "yes", "on")


def _float(name: str, default: float) -> float:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else float(value)


def _int(name: str, default: int) -> int:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else int(value)


def _str(name: str, default: str) -> str:
    value = os.getenv(name)
    return default if value is None or value.strip() == "" else value.strip()


def _testnet_env() -> bool:
    return _bool("USE_TESTNET", True)


def _key(kind: str) -> str:
    """مفاتيح Testnet ومفاتيح الحساب الحقيقي منفصلة تمامًا حتى لا يُخلط بينها."""
    prefix = "BINANCE_TESTNET_API_" if _testnet_env() else "BINANCE_API_"
    return _str(prefix + kind, "")


# سقف صلب لرأس المال في الحساب الحقيقي (USDT). لا يُغيَّر من .env عمدًا.
MAX_LIVE_CAPITAL_USDT = 100.0
LIVE_CONFIRM_PHRASE = "YES_REAL_MONEY"


def _list(name: str, default: str) -> List[str]:
    return [s.strip().upper() for s in _str(name, default).split(",") if s.strip()]


@dataclass(frozen=True)
class Config:
    api_key: str = field(default_factory=lambda: _key("KEY"), repr=False)
    api_secret: str = field(default_factory=lambda: _key("SECRET"), repr=False)
    live_confirm: str = field(default_factory=lambda: _str("LIVE_TRADING_CONFIRM", ""), repr=False)
    dry_run: bool = field(default_factory=lambda: _bool("DRY_RUN", True))
    use_testnet: bool = field(default_factory=lambda: _bool("USE_TESTNET", True))
    signal_data_source: str = field(default_factory=lambda: _str("SIGNAL_DATA_SOURCE", "testnet").lower())

    symbols: List[str] = field(default_factory=lambda: _list("SYMBOLS", "BTC/USDT,ETH/USDT"))
    timeframe: str = field(default_factory=lambda: _str("TIMEFRAME", "15m"))
    trend_timeframe: str = field(default_factory=lambda: _str("TREND_TIMEFRAME", "1h"))
    allocated_capital: float = field(default_factory=lambda: _float("ALLOCATED_CAPITAL", 1000.0))

    # المخاطر
    risk_per_trade: float = field(default_factory=lambda: _float("RISK_PER_TRADE", 0.005))
    max_position_pct: float = field(default_factory=lambda: _float("MAX_POSITION_PCT", 0.25))
    max_open_positions: int = field(default_factory=lambda: _int("MAX_OPEN_POSITIONS", 2))
    daily_max_loss_pct: float = field(default_factory=lambda: _float("DAILY_MAX_LOSS_PCT", 0.02))
    max_consecutive_losses: int = field(default_factory=lambda: _int("MAX_CONSECUTIVE_LOSSES", 3))
    cooldown_hours: float = field(default_factory=lambda: _float("COOLDOWN_HOURS", 12.0))
    max_total_drawdown_pct: float = field(default_factory=lambda: _float("MAX_TOTAL_DRAWDOWN_PCT", 0.06))
    flatten_on_daily_stop: bool = field(default_factory=lambda: _bool("FLATTEN_ON_DAILY_STOP", True))

    # الاستراتيجية: breakout (اختراق بزخم) | meanrev (شراء التصحيح داخل اتجاه صاعد)
    #             | sma_trend (يومي: امتلاك العملة ما دام الإغلاق فوق متوسط N يوم)
    strategy: str = field(default_factory=lambda: _str("STRATEGY", "breakout").lower())
    # معاملات sma_trend
    sma_period: int = field(default_factory=lambda: _int("SMA_PERIOD", 200))
    sma_stop_pct: float = field(default_factory=lambda: _float("SMA_STOP_PCT", 0.35))  # وقف كارثي فقط
    # معاملات meanrev
    mr_rsi_period: int = 2
    mr_rsi_entry: float = 10.0          # دخول عندما RSI(2) أقل من هذا
    mr_rsi_exit: float = 70.0           # خروج عندما RSI(2) أعلى من هذا
    mr_exit_ema: int = 5                # أو عندما يغلق السعر فوق EMA(5)
    mr_trend_ema: int = 200             # السعر فوق EMA200 على الإطار نفسه
    mr_atr_stop_mult: float = 2.5
    mr_take_profit_r: float = 3.0
    mr_max_hold_bars: int = 24
    ema_fast: int = 20
    ema_slow: int = 50
    trend_ema_fast: int = 50
    trend_ema_slow: int = 200
    trend_slope_bars: int = 5
    rsi_period: int = 14
    rsi_min: float = 52.0
    rsi_max: float = 70.0
    atr_period: int = 14
    atr_stop_mult: float = 1.5
    reward_risk: float = 2.0
    breakeven_at_r: float = 1.0
    max_hold_bars: int = 48
    breakout_lookback: int = 10
    max_extension_atr: float = 2.0
    min_atr_pct: float = 0.002
    max_atr_pct: float = 0.03
    bb_period: int = 20
    squeeze_lookback: int = 120
    squeeze_percentile: float = 0.20
    volume_ma: int = 20
    min_volume_ratio: float = 1.0

    # السيولة
    max_spread_bps: float = field(default_factory=lambda: _float("MAX_SPREAD_BPS", 8.0))
    min_quote_volume_24h: float = field(default_factory=lambda: _float("MIN_QUOTE_VOLUME_24H", 20_000_000))
    min_book_depth_quote: float = field(default_factory=lambda: _float("MIN_BOOK_DEPTH_QUOTE", 50_000))
    book_depth_levels: int = 10

    # التنفيذ
    fee_rate: float = field(default_factory=lambda: _float("FEE_RATE", 0.001))
    dry_run_slippage_bps: float = field(default_factory=lambda: _float("DRY_RUN_SLIPPAGE_BPS", 5.0))
    max_entry_deviation_bps: float = field(default_factory=lambda: _float("MAX_ENTRY_DEVIATION_BPS", 30.0))
    stop_limit_offset_pct: float = 0.003
    poll_seconds: int = field(default_factory=lambda: _int("POLL_SECONDS", 20))
    order_fill_timeout_s: int = 30
    max_order_attempts: int = 4
    equity_snapshot_minutes: int = 5
    run_days: float = field(default_factory=lambda: _float("RUN_DAYS", 7))
    db_path: str = field(default_factory=lambda: _str("DB_PATH", "data/bot.sqlite3"))
    log_dir: str = field(default_factory=lambda: _str("LOG_DIR", "logs"))

    @property
    def hold_bars(self) -> int:
        if self.strategy == "sma_trend":
            return 10 ** 9  # الخروج بالإشارة فقط
        return self.mr_max_hold_bars if self.strategy == "meanrev" else self.max_hold_bars

    @property
    def use_breakeven(self) -> bool:
        return self.strategy != "sma_trend"

    @property
    def live_money(self) -> bool:
        return not self.use_testnet and not self.dry_run

    def validate(self) -> None:
        if self.live_money:
            if self.live_confirm != LIVE_CONFIRM_PHRASE:
                raise ValueError(f"تداول بمال حقيقي يتطلب LIVE_TRADING_CONFIRM={LIVE_CONFIRM_PHRASE} صراحة.")
            if self.allocated_capital > MAX_LIVE_CAPITAL_USDT:
                raise ValueError(f"ALLOCATED_CAPITAL في الحساب الحقيقي لا يتجاوز {MAX_LIVE_CAPITAL_USDT} USDT.")
        if self.strategy not in ("breakout", "meanrev", "sma_trend"):
            raise ValueError("STRATEGY يجب أن يكون breakout أو meanrev أو sma_trend")
        if not 0 < self.max_total_drawdown_pct <= 0.6:
            raise ValueError("MAX_TOTAL_DRAWDOWN_PCT يجب أن يكون بين 0 و 60%")
        if not 0 < self.sma_stop_pct < 1:
            raise ValueError("SMA_STOP_PCT يجب أن يكون بين 0 و 1")
        if self.signal_data_source not in ("testnet", "mainnet"):
            raise ValueError("SIGNAL_DATA_SOURCE يجب أن يكون testnet أو mainnet")
        if not self.dry_run and (not self.api_key or not self.api_secret):
            raise ValueError("DRY_RUN=false يتطلب مفاتيح API في .env (Testnet أو الحقيقي حسب USE_TESTNET)")
        if not 0 < self.risk_per_trade <= 0.01:
            raise ValueError("RISK_PER_TRADE يجب أن يكون بين 0 و 1%")
        if not 0 < self.daily_max_loss_pct <= 0.05:
            raise ValueError("DAILY_MAX_LOSS_PCT يجب أن يكون بين 0 و 5%")
        if not 0 < self.max_position_pct <= 1:
            raise ValueError("MAX_POSITION_PCT يجب أن يكون بين 0 و 1")
        if self.max_consecutive_losses < 1:
            raise ValueError("MAX_CONSECUTIVE_LOSSES يجب أن يكون 1 على الأقل")
        if self.allocated_capital <= 0:
            raise ValueError("ALLOCATED_CAPITAL يجب أن يكون موجبًا")
        for s in self.symbols:
            if "/" not in s:
                raise ValueError(f"صيغة الرمز غير صحيحة: {s} (المطلوب مثل BTC/USDT)")
