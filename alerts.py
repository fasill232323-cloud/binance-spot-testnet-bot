"""تنبيهات بدون بوت وبدون مفاتيح: استراتيجية متوسط 200 يوم (BTC + ETH).
يعمل مرة يوميًا بعد إغلاق الشمعة اليومية (00:00 UTC). إذا تغيّرت الإشارة لعملة يفتح Issue
في المستودع، فيصل للمالك إشعار على الإيميل وتطبيق GitHub. لا يرسل أي أمر لأي منصة."""
import json
import os
import sys
import time
import urllib.request
from datetime import datetime, timezone

SYMBOLS = ["BTCUSDT", "ETHUSDT"]
NAMES = {"BTCUSDT": "بيتكوين BTC", "ETHUSDT": "إيثريوم ETH"}
SMA = int(os.getenv("SMA_PERIOD", "200"))
STATE = os.getenv("ALERTS_STATE", "state/alerts_state.json")
# مصادر بيانات عامة رسمية من Binance (بلا مفاتيح). الأول مخصص للبيانات العامة.
HOSTS = ["https://data-api.binance.vision", "https://api.binance.com", "https://api1.binance.com"]


def _get(url: str):
    req = urllib.request.Request(url, headers={"User-Agent": "sma-alerts/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def daily_closes(symbol: str):
    errors = []
    for host in HOSTS:
        try:
            rows = _get(f"{host}/api/v3/klines?symbol={symbol}&interval=1d&limit={SMA + 20}")
            now_ms = time.time() * 1000
            closed = [r for r in rows if r[6] < now_ms]          # الشموع المغلقة فقط
            return [(int(r[0]), float(r[4])) for r in closed], host
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{host}: {exc}")
    raise RuntimeError("كل مصادر البيانات فشلت: " + " | ".join(errors))


def signal(closes):
    if len(closes) < SMA:
        raise RuntimeError("بيانات غير كافية")
    last_ts, last = closes[-1]
    sma = sum(c for _, c in closes[-SMA:]) / SMA
    return ("IN" if last > sma else "OUT"), last, sma, last_ts


def open_issue(title: str, body: str) -> None:
    token, repo = os.getenv("GITHUB_TOKEN"), os.getenv("GITHUB_REPOSITORY")
    if not token or not repo:
        print("(لا يوجد GITHUB_TOKEN؛ طباعة فقط)\n", title, "\n", body)
        return
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}/issues", method="POST",
        data=json.dumps({"title": title, "body": body}).encode(),
        headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
                 "User-Agent": "sma-alerts/1.0"})
    with urllib.request.urlopen(req, timeout=20) as r:
        print("issue:", json.loads(r.read().decode())["html_url"])


BUY_STEPS = """**كيف تشتري (دقيقة واحدة):**
1. افتح Binance ← **تداول** ← **فوري (Spot)**.
2. اختر الزوج **{pair}**.
3. اختر **شراء** ← نوع الأمر **سوق (Market)**.
4. المبلغ: **نصف رأس مالك** (مثال: 50 ريال تقريبًا = 13 USDT).
5. اضغط **شراء**."""

SELL_STEPS = """**كيف تبيع (دقيقة واحدة):**
1. افتح Binance ← **تداول** ← **فوري (Spot)**.
2. اختر الزوج **{pair}**.
3. اختر **بيع** ← نوع الأمر **سوق (Market)**.
4. الكمية: **100%** من {coin}.
5. اضغط **بيع**."""


def main() -> int:
    state = {}
    if os.path.exists(STATE):
        with open(STATE) as f:
            state = json.load(f)
    first_run = not state
    lines, changed = [], []
    for sym in SYMBOLS:
        closes, host = daily_closes(sym)
        sig, last, sma, ts = signal(closes)
        day = datetime.fromtimestamp(ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        lines.append(f"{sym} {day}: close={last:.2f} sma{SMA}={sma:.2f} -> {sig} ({host})")
        prev = state.get(sym, {}).get("signal")
        if prev != sig:
            changed.append((sym, sig, last, sma, day))
        state[sym] = {"signal": sig, "close": last, "sma": round(sma, 2), "day": day}
    print("\n".join(lines))

    pair = lambda s: s.replace("USDT", "/USDT")
    for sym, sig, last, sma, day in changed:
        coin = sym.replace("USDT", "")
        info = (f"سعر الإغلاق ({day}): **{last:,.2f}$** — متوسط {SMA} يوم: **{sma:,.2f}$**\n\n"
                "⚠️ هذا تنبيه آلي من استراتيجية مختبرة على بيانات تاريخية، وليس ضمان ربح.")
        if sig == "IN":
            title = f"🟢 اشترِ {NAMES[sym]}"
            body = (f"{'(أول تشغيل) ' if first_run else ''}السعر **فوق** متوسط {SMA} يوم.\n\n"
                    + BUY_STEPS.format(pair=pair(sym)) + "\n\n" + info)
        else:
            if first_run:
                title = f"⚪ لا تشترِ {NAMES[sym]} الآن"
                body = (f"(أول تشغيل) السعر **تحت** متوسط {SMA} يوم. انتظر تنبيه «اشترِ».\n\n" + info)
            else:
                title = f"🔴 بِع {NAMES[sym]}"
                body = (f"السعر نزل **تحت** متوسط {SMA} يوم.\n\n"
                        + SELL_STEPS.format(pair=pair(sym), coin=coin) + "\n\n" + info)
        open_issue(title, body)

    os.makedirs(os.path.dirname(STATE) or ".", exist_ok=True)
    with open(STATE, "w") as f:
        json.dump(state, f, ensure_ascii=False, indent=2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
