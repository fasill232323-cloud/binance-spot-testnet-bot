"""منصة وهمية للاختبار دون شبكة: تحاكي واجهة ccxt المستخدمة فقط."""
import time

import ccxt
import numpy as np


def make_trend_pullback_breakout(n: int, tf_ms: int, seed: int = 2, trend: float = 0.0008,
                                 pull: int = 16, pull_ret: float = -0.0015, rec: int = 5, rec_ret: float = 0.003):
    """اتجاه صاعد -> تصحيح -> ارتداد يخترق قمة آخر 10 شموع بحجم أعلى (سيناريو حتمي للاختبار)."""
    rng = np.random.default_rng(seed)
    now_ms = int(time.time() * 1000)
    ts0 = (now_ms // tf_ms) * tf_ms - n * tf_ms
    steps = [trend] * (n - pull - rec) + [pull_ret] * pull + [rec_ret] * rec
    rows, price = [], 100.0
    for i, d in enumerate(steps):
        o = price
        c = o * (1 + d + rng.normal(0, 0.0015))
        h = max(o, c) * (1 + abs(rng.normal(0, 0.001)))
        l = min(o, c) * (1 - abs(rng.normal(0, 0.001)))
        v = 100 + rng.normal(0, 5) if i < n - 1 else 300.0
        rows.append([ts0 + i * tf_ms, o, h, l, c, v])
        price = c
    return rows


class FakeExchange:
    def __init__(self, price: float = 100.0):
        self.markets = {"BTC/USDT": {"symbol": "BTC/USDT", "limits": {"amount": {"min": 0.0001},
                                                                    "cost": {"min": 5.0}}}}
        self.price = price
        self.orders = {}
        self.create_calls = []
        self.fail_next_create = None      # exception instance to raise on next create
        self.land_on_failure = False      # إن فشل الطلب شبكيًا، هل وصل فعلًا؟
        self.ohlcv = {}
        self.balances = {"USDT": 100000.0, "BTC": 0.0}
        self._id = 0

    parse_timeframe = staticmethod(ccxt.Exchange.parse_timeframe)

    def load_markets(self):
        return self.markets

    def market(self, symbol):
        return self.markets[symbol]

    def amount_to_precision(self, symbol, amount):
        return f"{np.floor(amount * 1e5) / 1e5:.5f}"

    def price_to_precision(self, symbol, price):
        return f"{price:.2f}"

    def fetch_ohlcv(self, symbol, timeframe, since=None, limit=100):
        tf_ms = self.parse_timeframe(timeframe) * 1000
        key = (symbol, timeframe)
        if key not in self.ohlcv:
            self.ohlcv[key] = make_trend_pullback_breakout(400, tf_ms)
        return self.ohlcv[key][-limit:]

    def fetch_ticker(self, symbol):
        return {"last": self.price, "close": self.price, "quoteVolume": 5e8}

    def fetch_order_book(self, symbol, limit=20):
        p = self.price
        return {"bids": [[p * (1 - 0.0001 * i), 1000.0] for i in range(1, 21)],
                "asks": [[p * (1 + 0.0001 * i), 1000.0] for i in range(1, 21)]}

    def fetch_balance(self):
        return {k: {"free": v} for k, v in self.balances.items()}

    def _new_order(self, symbol, otype, side, amount, price, params):
        self._id += 1
        oid = str(self._id)
        status = "closed" if otype == "market" else "open"
        fill_price = self.price
        o = {"id": oid, "clientOrderId": params.get("newClientOrderId"), "symbol": symbol, "type": otype,
             "side": side, "amount": amount, "price": price, "stopPrice": params.get("stopPrice"),
             "status": status, "filled": amount if status == "closed" else 0.0,
             "average": fill_price if status == "closed" else None,
             "cost": amount * fill_price if status == "closed" else 0.0, "fees": []}
        self.orders[oid] = o
        if status == "closed":
            if side == "buy":
                self.balances["BTC"] += amount
                self.balances["USDT"] -= amount * fill_price
            else:
                self.balances["BTC"] -= amount
                self.balances["USDT"] += amount * fill_price
        elif side == "sell":
            self.balances["BTC"] -= amount  # محجوز
        return o

    def create_order(self, symbol, otype, side, amount, price=None, params=None):
        params = params or {}
        self.create_calls.append((symbol, otype, side, amount, price, dict(params)))
        if self.fail_next_create is not None:
            exc, self.fail_next_create = self.fail_next_create, None
            if self.land_on_failure:
                self._new_order(symbol, otype, side, amount, price, params)
            raise exc
        return self._new_order(symbol, otype, side, amount, price, params)

    def fetch_order(self, id, symbol=None, params=None):
        params = params or {}
        cid = params.get("origClientOrderId")
        if cid:
            for o in self.orders.values():
                if o["clientOrderId"] == cid:
                    return dict(o)
            raise ccxt.OrderNotFound("Order does not exist.")
        if id in self.orders:
            return dict(self.orders[id])
        raise ccxt.OrderNotFound("Order does not exist.")

    def cancel_order(self, id, symbol=None, params=None):
        o = self.orders.get(id)
        if o is None or o["status"] != "open":
            raise ccxt.OrderNotFound("Unknown order sent.")
        o["status"] = "canceled"
        if o["side"] == "sell":
            self.balances["BTC"] += o["amount"]
        return dict(o)

    def trigger_stops(self):
        for o in self.orders.values():
            if o["status"] == "open" and o["stopPrice"] and self.price <= float(o["stopPrice"]):
                o.update(status="closed", filled=o["amount"], average=float(o["price"]),
                         cost=o["amount"] * float(o["price"]))
                self.balances["USDT"] += o["amount"] * float(o["price"])
