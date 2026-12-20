"""جلب الشموع المغلقة فقط، الأسعار، ومقاييس السيولة (السبريد، الحجم، العمق)."""
import time
from typing import Dict

import pandas as pd

from .exchange import call_with_retry


class MarketData:
    def __init__(self, data_exchange, cfg, log):
        self.ex = data_exchange
        self.cfg = cfg
        self.log = log

    def closed_ohlcv(self, symbol: str, timeframe: str, limit: int) -> pd.DataFrame:
        raw = call_with_retry(self.ex.fetch_ohlcv, symbol, timeframe, None, limit + 1, log=self.log)
        df = pd.DataFrame(raw, columns=["ts", "open", "high", "low", "close", "volume"])
        if df.empty:
            return df
        tf_ms = self.ex.parse_timeframe(timeframe) * 1000
        now_ms = int(time.time() * 1000)
        if df["ts"].iloc[-1] + tf_ms > now_ms:  # الشمعة الأخيرة ما زالت تتشكل
            df = df.iloc[:-1]
        return df.reset_index(drop=True).astype(
            {"open": float, "high": float, "low": float, "close": float, "volume": float})

    def last_price(self, symbol: str) -> float:
        t = call_with_retry(self.ex.fetch_ticker, symbol, log=self.log)
        price = t.get("last") or t.get("close")
        if not price:
            raise RuntimeError(f"no price for {symbol}")
        return float(price)

    def liquidity(self, symbol: str) -> Dict[str, float]:
        ticker = call_with_retry(self.ex.fetch_ticker, symbol, log=self.log)
        book = call_with_retry(self.ex.fetch_order_book, symbol, 20, log=self.log)
        bids, asks = book.get("bids") or [], book.get("asks") or []
        if not bids or not asks:
            return {"spread_bps": float("inf"), "quote_volume_24h": 0.0, "bid_depth_quote": 0.0,
                    "ask_depth_quote": 0.0, "bid": 0.0, "ask": 0.0}
        bid, ask = float(bids[0][0]), float(asks[0][0])
        mid = (bid + ask) / 2.0
        n = self.cfg.book_depth_levels
        qv = ticker.get("quoteVolume")
        if qv is None and ticker.get("baseVolume") is not None:
            qv = float(ticker["baseVolume"]) * mid
        return {
            "spread_bps": (ask - bid) / mid * 10_000.0,
            "quote_volume_24h": float(qv or 0.0),
            "bid_depth_quote": sum(float(p) * float(a) for p, a, *_ in bids[:n]),
            "ask_depth_quote": sum(float(p) * float(a) for p, a, *_ in asks[:n]),
            "bid": bid,
            "ask": ask,
        }
