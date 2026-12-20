"""تسجيل موحّد: ملف دوّار + الطرفية، مع حجب أي سر قد يظهر في الرسائل."""
import logging
import os
import re
from logging.handlers import RotatingFileHandler

_SECRET_PATTERN = re.compile(r"(api[_-]?key|secret|signature)=([^&\s]+)", re.IGNORECASE)


class _RedactFilter(logging.Filter):
    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = _SECRET_PATTERN.sub(r"\1=***", str(record.msg))
        return True


def setup_logger(log_dir: str, name: str = "bot") -> logging.Logger:
    os.makedirs(log_dir, exist_ok=True)
    logger = logging.getLogger(name)
    if logger.handlers:
        return logger
    logger.setLevel(logging.INFO)
    fmt = logging.Formatter("%(asctime)s | %(levelname)-7s | %(message)s", "%Y-%m-%d %H:%M:%S")
    file_handler = RotatingFileHandler(os.path.join(log_dir, "bot.log"), maxBytes=5_000_000,
                                       backupCount=10, encoding="utf-8")
    file_handler.setFormatter(fmt)
    console = logging.StreamHandler()
    console.setFormatter(fmt)
    redact = _RedactFilter()
    file_handler.addFilter(redact)
    console.addFilter(redact)
    logger.addHandler(file_handler)
    logger.addHandler(console)
    return logger
