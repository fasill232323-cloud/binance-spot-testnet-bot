"""نقطة تشغيل للبوت عبر الويب (لخادم PythonAnywhere المجاني الذي لا يسمح بالمهام المجدولة).
GitHub Actions يطلب /tick مرة يوميًا، فيشغّل run_daily.sh هنا (خادم أوروبي غير محظور من Binance).
آمن للتكرار: البوت لا يتصرف إلا على شمعة يومية جديدة مغلقة، ومع ذلك هناك فاصل 10 دقائق بين التشغيلات."""
import hashlib
import pathlib
import re
import subprocess
import time

from flask import Flask, Response

app = Flask(__name__)
BASE = pathlib.Path(__file__).resolve().parent
MIN_GAP_S = 600
# بصمة النسخة المحمّلة: run_bot.sh يعيد تحميل الموقع إذا تغيّر webapp.py بعد git pull
try:
    (BASE / "data").mkdir(parents=True, exist_ok=True)
    (BASE / "data" / "webapp_loaded_hash").write_text(
        hashlib.sha256(pathlib.Path(__file__).read_bytes()).hexdigest())
except OSError:
    pass
# لا نعرض المبالغ في الرد (المستودع عام)
_REDACT = re.compile(r"((?:cash|equity|qty|free \w+)=)[-0-9.]+")


def _text(body: str, status: int = 200) -> Response:
    return Response(body, status=status, mimetype="text/plain")


@app.route("/")
def index():
    return _text("ok\n")


@app.route("/tick")
def tick():
    return _run("run_daily.sh", "last_tick")


@app.route("/tick_demo")
def tick_demo():
    return _run("run_demo.sh", "last_tick_demo")


def _run(script: str, stamp_name: str):
    stamp = BASE / "data" / stamp_name
    now = time.time()
    try:
        last = float(stamp.read_text())
    except (OSError, ValueError):
        last = 0.0
    if now - last < MIN_GAP_S:
        return _text(f"skipped: last run {int(now - last)}s ago\n")
    stamp.parent.mkdir(parents=True, exist_ok=True)
    stamp.write_text(str(now))
    try:
        p = subprocess.run(["bash", str(BASE / script)], capture_output=True, text=True, timeout=240)
    except subprocess.TimeoutExpired:
        return _text("exit=timeout\n", 500)
    lines = [l for l in (p.stdout + p.stderr).splitlines()
             if any(k in l for k in ("| INFO", "| WARNING", "| ERROR", "| CRITICAL", "Error", "kill_switch",
                                     "uncertain_orders", "halted_day", "trades", "PnL", "pnl", "win",
                                     "profit", "drawdown", "fees"))]
    body = f"exit={p.returncode}\n" + "\n".join(_REDACT.sub(r"\1***", l) for l in lines[-40:]) + "\n"
    return _text(body, 200 if p.returncode == 0 else 500)
