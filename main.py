"""نقطة التشغيل.
  python main.py                      تشغيل البوت (DRY_RUN افتراضيًا)
  python main.py --once               دورة واحدة ثم خروج (للتشغيل المجدول)
  python main.py --status             عرض حالة المخاطر والمراكز
  python main.py --reset-kill-switch  إعادة تفعيل البوت بعد Kill Switch (قرار يدوي واعٍ)
"""
import argparse
import fcntl
import os
import sys

from config import Config
from bot.logger import setup_logger


def acquire_single_instance_lock(path: str):
    os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
    handle = open(path, "w")
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        print("نسخة أخرى من البوت تعمل بالفعل على نفس قاعدة البيانات. خروج.")
        sys.exit(1)
    handle.write(str(os.getpid()))
    handle.flush()
    return handle


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--once", action="store_true")
    parser.add_argument("--reset-kill-switch", action="store_true")
    args = parser.parse_args()

    cfg = Config()
    cfg.validate()
    log = setup_logger(cfg.log_dir)

    if args.status or args.reset_kill_switch:
        from bot.storage import Storage
        db = Storage(cfg.db_path)
        if args.reset_kill_switch:
            cash = float(db.get_state("cash", cfg.allocated_capital))
            db.set_state("kill_switch", False)
            db.set_state("peak_equity", cash)
            db.set_state("consecutive_losses", 0)
            log.warning(f"kill switch reset manually; peak_equity set to cash={cash:.2f}")
        for key in ("cash", "peak_equity", "day", "day_start_equity", "halted_day", "consecutive_losses",
                    "cooldown_until", "kill_switch", "uncertain_orders", "run_started"):
            print(f"{key:20s} {db.get_state(key)}")
        for p in db.get_open_positions():
            print(f"OPEN #{p['id']} {p['symbol']} qty={p['qty']} entry={p['entry_price']} stop={p['stop']} "
                  f"tp={p['take_profit']} exchange_stop={p['stop_order_id']}")
        return

    lock = acquire_single_instance_lock(cfg.db_path + ".lock")
    from bot.engine import Engine
    if cfg.dry_run:
        log.info("DRY_RUN=true: no orders will be sent to Binance (simulated fills).")
    else:
        target = "Binance SPOT TESTNET" if cfg.use_testnet else "Binance SPOT LIVE (REAL MONEY)"
        log.warning(f"DRY_RUN=false: REAL orders will be sent to {target}.")
    try:
        if args.once:
            code = Engine(cfg, log).run_once()
            lock.close()
            sys.exit(code)
        Engine(cfg, log).run()
    finally:
        lock.close()


if __name__ == "__main__":
    main()
