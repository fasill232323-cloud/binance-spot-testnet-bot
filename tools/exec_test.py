"""اختبار تنفيذ حقيقي على Binance Spot TESTNET (فلوس وهمية فقط):
شراء بالسوق بقيمة ~15 USDT ← وقف خسارة على المنصة ← إلغاؤه ← بيع بالسوق.
يستخدم كود البوت نفسه (OrderExecutor). المفاتيح من ~/testnet_secrets.env ولا تُطبع أبدًا."""
import dataclasses
import logging
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from dotenv import dotenv_values  # noqa: E402

from bot.exchange import build_trading_exchange  # noqa: E402
from bot.execution import OrderExecutor  # noqa: E402
from bot.storage import Storage  # noqa: E402
from config import Config  # noqa: E402

SYMBOL = "BTC/USDT"
SPEND_USDT = 15.0


def run(ex=None, secrets_path=os.path.expanduser("~/testnet_secrets.env"), db_path=None) -> int:
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    log = logging.getLogger("exec_test")
    sec = dotenv_values(secrets_path) if os.path.exists(secrets_path) else {}
    key, secret = sec.get("BINANCE_TESTNET_API_KEY", ""), sec.get("BINANCE_TESTNET_API_SECRET", "")
    if ex is None and (not key or not secret):
        print(f"FAIL: ملف المفاتيح غير موجود أو ناقص: {secrets_path}")
        return 2
    run_id = int(time.time())
    db_path = db_path or os.path.join("data", f"exec_test_{run_id}.sqlite3")
    os.makedirs(os.path.dirname(db_path) or ".", exist_ok=True)
    cfg = dataclasses.replace(Config(), use_testnet=True, dry_run=False, api_key=key, api_secret=secret,
                              symbols=[SYMBOL], db_path=db_path)
    ex = ex or build_trading_exchange(cfg)
    assert cfg.use_testnet, "testnet only"
    ex.load_markets()
    exe = OrderExecutor(ex, cfg, Storage(db_path), log)
    usdt0 = exe.free_balance("USDT")
    print(f"1) رصيد USDT التجريبي قبل: {usdt0:.2f}")
    price = float(ex.fetch_ticker(SYMBOL)["last"])
    qty = float(ex.amount_to_precision(SYMBOL, SPEND_USDT / price))
    buy = exe.market(SYMBOL, "buy", qty, price, price, f"xt-b-{run_id}")
    if buy is None:
        print("FAIL: أمر الشراء لم يُنفذ")
        return 1
    print(f"2) شراء: {buy.qty} BTC بسعر {buy.avg_price:.2f} (رسوم {buy.fee_quote:.4f} USDT)")
    held = float(ex.amount_to_precision(SYMBOL, buy.qty - buy.fee_base))
    stop_id = exe.place_stop_loss(SYMBOL, held, buy.avg_price * 0.9, f"xt-sl-{run_id}")
    st = exe.fetch_order(SYMBOL, stop_id) if stop_id else {}
    print(f"3) وقف خسارة على المنصة: id={stop_id} الحالة={st.get('status')} عند {buy.avg_price * 0.9:.2f}")
    if stop_id:
        c = exe.cancel(SYMBOL, stop_id)
        print(f"4) إلغاء الوقف: {c.get('status')}")
    sell = exe.market(SYMBOL, "sell", held, price, price, f"xt-s-{run_id}")
    if sell is None:
        print("FAIL: أمر البيع لم يُنفذ")
        return 1
    print(f"5) بيع: {sell.qty} BTC بسعر {sell.avg_price:.2f}")
    usdt1 = exe.free_balance("USDT")
    print(f"6) رصيد USDT بعد: {usdt1:.2f} (الفرق {usdt1 - usdt0:+.4f})")
    ok = stop_id is not None and st.get("status") == "open"
    print("RESULT: PASS ✅" if ok else "RESULT: PARTIAL ⚠️ (الشراء والبيع نجحا لكن الوقف لم يتأكد)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(run())
