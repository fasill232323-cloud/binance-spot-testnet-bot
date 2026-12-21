"""إنشاء عملاء ccxt + غلاف إعادة محاولة لطلبات القراءة فقط (آمنة للتكرار)."""
import os
import time
from typing import Any, Callable

import ccxt


def _proxy_config() -> dict:
    """ccxt لا يقرأ متغيرات البروكسي من البيئة تلقائيًا (مثل خوادم PythonAnywhere)."""
    proxy = os.getenv("HTTPS_PROXY") or os.getenv("https_proxy")
    return {"httpsProxy": proxy} if proxy else {}


def build_trading_exchange(cfg) -> ccxt.binance:
    ex = ccxt.binance({
        **_proxy_config(),
        "apiKey": cfg.api_key or None,
        "secret": cfg.api_secret or None,
        "enableRateLimit": True,
        "timeout": 15000,
        "options": {"defaultType": "spot", "fetchMarkets": ["spot"],
                    "adjustForTimeDifference": True, "recvWindow": 10000},
    })
    if cfg.use_testnet:
        ex.set_sandbox_mode(True)  # Spot Testnet: testnet.binance.vision
    return ex


def build_data_exchange(cfg, trading_exchange: ccxt.binance) -> ccxt.binance:
    if cfg.signal_data_source == "testnet":
        return trading_exchange
    # بيانات عامة من الحساب الحقيقي بلا مفاتيح إطلاقًا (قراءة فقط)
    return ccxt.binance({**_proxy_config(), "enableRateLimit": True, "timeout": 15000,
                        "options": {"defaultType": "spot", "fetchMarkets": ["spot"]}})


def call_with_retry(fn: Callable[..., Any], *args: Any, log=None, attempts: int = 5,
                    base_delay: float = 1.0, **kwargs: Any) -> Any:
    """لطلبات القراءة فقط. لا تُستخدم أبدًا لإنشاء الأوامر."""
    last_exc: Exception = RuntimeError("no attempt")
    for i in range(attempts):
        try:
            return fn(*args, **kwargs)
        except (ccxt.RateLimitExceeded, ccxt.DDoSProtection) as exc:
            last_exc = exc
            delay = base_delay * (2 ** i) * 3
        except ccxt.NetworkError as exc:
            last_exc = exc
            delay = base_delay * (2 ** i)
        if log:
            log.warning(f"read retry {i + 1}/{attempts} {getattr(fn, '__name__', fn)}: "
                        f"{type(last_exc).__name__}: {last_exc}; sleep {delay:.1f}s")
        time.sleep(min(delay, 60))
    raise last_exc
