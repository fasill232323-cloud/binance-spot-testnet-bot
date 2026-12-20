"""تنزيل بيانات تاريخية حقيقية لشموع Binance Spot (بلا مفاتيح API).
المصدر الافتراضي: data.binance.vision (ملفات ZIP شهرية/يومية مع تحقق SHA256).
البديل: --source api عبر ccxt (api.binance.com) إذا كان الأول محجوبًا.

مثال:
  python -m backtest.fetch_history --symbols BTC/USDT,ETH/USDT --start 2024-01-01 --end 2026-11-30
"""
import argparse
import hashlib
import io
import os
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from typing import List, Optional

import pandas as pd
import requests

BASE = "https://data.binance.vision/data/spot"
COLS = ["ts", "open", "high", "low", "close", "volume", "quote_volume"]


def _get(url: str, retries: int = 4) -> Optional[bytes]:
    for i in range(retries):
        try:
            r = requests.get(url, timeout=60)
            if r.status_code == 404:
                return None
            r.raise_for_status()
            return r.content
        except requests.RequestException as exc:
            if i == retries - 1:
                raise
            print(f"  retry {i + 1}: {exc}")
            time.sleep(2 * (i + 1))
    return None


def _parse_zip(content: bytes) -> pd.DataFrame:
    with zipfile.ZipFile(io.BytesIO(content)) as zf:
        name = zf.namelist()[0]
        raw = pd.read_csv(zf.open(name), header=None)
    if not str(raw.iloc[0, 0]).strip().isdigit():  # بعض الملفات قد تحتوي ترويسة
        raw = raw.iloc[1:]
    df = pd.DataFrame({
        "ts": raw[0].astype("int64"),
        "open": raw[1].astype(float), "high": raw[2].astype(float), "low": raw[3].astype(float),
        "close": raw[4].astype(float), "volume": raw[5].astype(float), "quote_volume": raw[7].astype(float),
    })
    # منذ 2025 تُنشر طوابع Spot بالميكروثانية في data.binance.vision
    df.loc[df["ts"] > 10 ** 14, "ts"] //= 1000
    return df


def _fetch_file(url: str, cache_path: str, verify: bool = True) -> Optional[pd.DataFrame]:
    if os.path.exists(cache_path):
        with open(cache_path, "rb") as fh:
            return _parse_zip(fh.read())
    content = _get(url)
    if content is None:
        return None
    if verify:
        checksum = _get(url + ".CHECKSUM")
        if checksum:
            expected = checksum.decode().split()[0].strip()
            actual = hashlib.sha256(content).hexdigest()
            if expected != actual:
                raise ValueError(f"checksum mismatch for {url}")
    os.makedirs(os.path.dirname(cache_path), exist_ok=True)
    with open(cache_path, "wb") as fh:
        fh.write(content)
    return _parse_zip(content)


def _months(start: date, end: date) -> List[date]:
    out, d = [], date(start.year, start.month, 1)
    while d <= end:
        out.append(d)
        d = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return out


def download_vision(symbol: str, tf: str, start: date, end: date, out_dir: str) -> pd.DataFrame:
    pair = symbol.replace("/", "")
    today = datetime.now(timezone.utc).date()
    current_month = date(today.year, today.month, 1)
    frames = []
    for m in _months(start, end):
        if m < current_month:
            tag = m.strftime("%Y-%m")
            url = f"{BASE}/monthly/klines/{pair}/{tf}/{pair}-{tf}-{tag}.zip"
            df = _fetch_file(url, os.path.join(out_dir, "raw", pair, f"{pair}-{tf}-{tag}.zip"))
            print(f"  {pair} {tag}: {'ok' if df is not None else 'missing'}")
            if df is not None:
                frames.append(df)
        else:  # الشهر الحالي: ملفات يومية حتى أمس
            d = max(m, start)
            last = min(end, today - timedelta(days=1))
            while d <= last:
                tag = d.strftime("%Y-%m-%d")
                url = f"{BASE}/daily/klines/{pair}/{tf}/{pair}-{tf}-{tag}.zip"
                df = _fetch_file(url, os.path.join(out_dir, "raw", pair, f"{pair}-{tf}-{tag}.zip"))
                if df is not None:
                    frames.append(df)
                d += timedelta(days=1)
    if not frames:
        raise RuntimeError(f"no data downloaded for {symbol}")
    return pd.concat(frames, ignore_index=True)


def download_api(symbol: str, tf: str, start: date, end: date) -> pd.DataFrame:
    import ccxt
    ex = ccxt.binance({"enableRateLimit": True, "options": {"defaultType": "spot"}})
    since = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    until = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp() * 1000) + 86_400_000
    rows = []
    while since < until:
        batch = ex.fetch_ohlcv(symbol, tf, since, 1000)
        if not batch:
            break
        rows.extend(batch)
        since = batch[-1][0] + 1
        print(f"  {symbol}: {len(rows)} bars", end="\r")
    df = pd.DataFrame(rows, columns=COLS[:6])
    df["quote_volume"] = df["volume"] * df["close"]  # تقريب: الـ API لا يرجع حجم التسعير
    return df


def clean(df: pd.DataFrame, start: date, end: date) -> pd.DataFrame:
    lo = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    hi = int(datetime(end.year, end.month, end.day, tzinfo=timezone.utc).timestamp() * 1000) + 86_400_000
    df = df[(df["ts"] >= lo) & (df["ts"] < hi)]
    return df.drop_duplicates("ts").sort_values("ts").reset_index(drop=True)[COLS]


def history_path(out_dir: str, symbol: str, tf: str) -> str:
    return os.path.join(out_dir, f"{symbol.replace('/', '')}_{tf}.csv")


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--symbols", default="BTC/USDT,ETH/USDT")
    p.add_argument("--timeframe", default="15m")
    p.add_argument("--start", default="2024-01-01")
    p.add_argument("--end", default=(datetime.now(timezone.utc).date() - timedelta(days=1)).isoformat())
    p.add_argument("--source", choices=["vision", "api"], default="vision")
    p.add_argument("--out", default="data/history")
    a = p.parse_args()
    start, end = date.fromisoformat(a.start), date.fromisoformat(a.end)
    os.makedirs(a.out, exist_ok=True)
    for symbol in [s.strip().upper() for s in a.symbols.split(",") if s.strip()]:
        print(f"{symbol} {a.timeframe} {start} -> {end} via {a.source}")
        raw = (download_vision(symbol, a.timeframe, start, end, a.out) if a.source == "vision"
               else download_api(symbol, a.timeframe, start, end))
        df = clean(raw, start, end)
        gaps = int((df["ts"].diff().dropna() != df["ts"].diff().median()).sum())
        path = history_path(a.out, symbol, a.timeframe)
        df.to_csv(path, index=False)
        print(f"  saved {len(df)} bars -> {path} (irregular gaps: {gaps})")


if __name__ == "__main__":
    main()
