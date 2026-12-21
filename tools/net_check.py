"""تشخيص اتصال الخادم بـ Binance (قراءة فقط، بلا مفاتيح). يطبع سطرًا واحدًا لكل اختبار."""
import os
import time

import sys

import requests

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

URL = "https://api.binance.com/api/v3/exchangeInfo"
print("proxy env:", bool(os.getenv("https_proxy") or os.getenv("HTTPS_PROXY")))
for name, url, timeout in [("one_symbol", URL + "?symbol=BTCUSDT", 30),
                           ("klines", "https://api.binance.com/api/v3/klines?symbol=BTCUSDT&interval=1d&limit=5", 30),
                           ("full_info", URL, 90)]:
    t = time.time()
    try:
        r = requests.get(url, timeout=timeout)
        print(f"{name}: HTTP {r.status_code} {len(r.content)//1024}KB {time.time()-t:.1f}s")
    except Exception as e:  # noqa: BLE001
        print(f"{name}: FAIL {type(e).__name__} {str(e)[:150]} {time.time()-t:.1f}s")
try:
    import ccxt
    from bot.exchange import _proxy_config
    ex = ccxt.binance({**_proxy_config(), "timeout": 90000, "options": {"defaultType": "spot", "fetchMarkets": ["spot"]}})
    t = time.time()
    ex.load_markets()
    print(f"ccxt: OK {len(ex.markets)} markets {time.time()-t:.1f}s")
except Exception as e:  # noqa: BLE001
    print(f"ccxt: FAIL {type(e).__name__} {str(e)[:200]}")
