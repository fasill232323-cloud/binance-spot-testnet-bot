"""نقطة تشغيل للبوت عبر الويب (لخادم PythonAnywhere المجاني الذي لا يسمح بالمهام المجدولة).
GitHub Actions يطلب /tick مرة يوميًا، فيشغّل run_daily.sh هنا (خادم أوروبي غير محظور من Binance).
آمن للتكرار: البوت لا يتصرف إلا على شمعة يومية جديدة مغلقة، ومع ذلك هناك فاصل 10 دقائق بين التشغيلات."""
import pathlib
import re
import subprocess
import time

from flask import Flask, Response

app = Flask(__name__)
BASE = pathlib.Path(__file__).resolve().parent
STAMP = BASE / "data" / "last_tick"
MIN_GAP_S = 600
# لا نعرض المبالغ في الرد (المستودع عام)
_REDACT = re.compile(r"((?:cash|equity|qty|free \w+)=)[-0-9.]+")


def _text(body: str, status: int = 200) -> Response:
    return Response(body, status=status, mimetype="text/plain")


@app.route("/")
def index():
    return _text("ok\n")


@app.route("/tick")
def tick():
    now = time.time()
    try:
        last = float(STAMP.read_text())
    except (OSError, ValueError):
        last = 0.0
    if now - last < MIN_GAP_S:
        return _text(f"skipped: last run {int(now - last)}s ago\n")
    STAMP.parent.mkdir(parents=True, exist_ok=True)
    STAMP.write_text(str(now))
    try:
        p = subprocess.run(["bash", str(BASE / "run_daily.sh")], capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return _text("exit=timeout\n", 500)
    lines = [l for l in (p.stdout + p.stderr).splitlines()
             if any(k in l for k in ("| INFO", "| WARNING", "| ERROR", "| CRITICAL", "Error", "kill_switch",
                                     "uncertain_orders", "halted_day"))]
    body = f"exit={p.returncode}\n" + "\n".join(_REDACT.sub(r"\1***", l) for l in lines[-40:]) + "\n"
    return _text(body, 200 if p.returncode == 0 else 500)
