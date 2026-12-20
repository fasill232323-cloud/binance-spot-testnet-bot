"""SQLite: الأوامر (للـ idempotency)، المراكز/الصفقات، لقطات الرصيد، وحالة المخاطر الدائمة."""
import json
import os
import sqlite3
import time
from typing import Any, Dict, List, Optional

SCHEMA = """
CREATE TABLE IF NOT EXISTS orders (
    client_id   TEXT PRIMARY KEY,
    symbol      TEXT NOT NULL,
    side        TEXT NOT NULL,
    type        TEXT NOT NULL,
    qty         REAL NOT NULL,
    price       REAL,
    status      TEXT NOT NULL,          -- PENDING | NEW | FILLED | CANCELED | REJECTED | UNKNOWN
    exchange_id TEXT,
    filled      REAL DEFAULT 0,
    avg_price   REAL,
    fee_quote   REAL DEFAULT 0,
    created_at  REAL NOT NULL,
    updated_at  REAL NOT NULL,
    note        TEXT
);
CREATE TABLE IF NOT EXISTS positions (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol             TEXT NOT NULL,
    status             TEXT NOT NULL,   -- OPEN | CLOSED
    mode               TEXT NOT NULL,   -- DRY_RUN | TESTNET
    entry_time         REAL NOT NULL,
    entry_bar_ts       INTEGER NOT NULL,
    signal_price       REAL NOT NULL,
    entry_price        REAL NOT NULL,
    qty                REAL NOT NULL,
    cost_quote         REAL NOT NULL,
    initial_stop       REAL NOT NULL,
    stop               REAL NOT NULL,
    take_profit        REAL NOT NULL,
    atr                REAL NOT NULL,
    entry_fee          REAL NOT NULL,
    entry_slippage_bps REAL NOT NULL,
    entry_reason       TEXT,
    entry_client_id    TEXT UNIQUE,
    stop_order_id      TEXT,
    stop_order_seq     INTEGER DEFAULT 0,
    exit_seq           INTEGER DEFAULT 0,
    exit_time          REAL,
    exit_price         REAL,
    expected_exit      REAL,
    exit_fee           REAL,
    exit_slippage_bps  REAL,
    exit_reason        TEXT,
    pnl                REAL,
    pnl_pct            REAL,
    r_multiple         REAL
);
CREATE TABLE IF NOT EXISTS equity (
    ts             REAL NOT NULL,
    equity         REAL NOT NULL,
    cash           REAL NOT NULL,
    open_positions INTEGER NOT NULL,
    prices         TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS state (
    key   TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
"""


class Storage:
    def __init__(self, path: str):
        os.makedirs(os.path.dirname(path) or ".", exist_ok=True)
        self.conn = sqlite3.connect(path, isolation_level=None, timeout=30)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.executescript(SCHEMA)

    # ---------- state ----------
    def get_state(self, key: str, default: Any = None) -> Any:
        row = self.conn.execute("SELECT value FROM state WHERE key=?", (key,)).fetchone()
        return default if row is None else json.loads(row["value"])

    def set_state(self, key: str, value: Any) -> None:
        self.conn.execute("INSERT INTO state(key,value) VALUES(?,?) "
                          "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, json.dumps(value)))

    # ---------- orders ----------
    def get_order(self, client_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM orders WHERE client_id=?", (client_id,)).fetchone()
        return dict(row) if row else None

    def insert_order_intent(self, client_id: str, symbol: str, side: str, otype: str,
                            qty: float, price: Optional[float]) -> None:
        now = time.time()
        self.conn.execute(
            "INSERT OR IGNORE INTO orders(client_id,symbol,side,type,qty,price,status,created_at,updated_at) "
            "VALUES(?,?,?,?,?,?, 'PENDING', ?, ?)", (client_id, symbol, side, otype, qty, price, now, now))

    def update_order(self, client_id: str, **fields: Any) -> None:
        if not fields:
            return
        fields["updated_at"] = time.time()
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE orders SET {cols} WHERE client_id=?", (*fields.values(), client_id))

    def orders_with_status(self, statuses: List[str]) -> List[Dict[str, Any]]:
        marks = ",".join("?" for _ in statuses)
        rows = self.conn.execute(f"SELECT * FROM orders WHERE status IN ({marks})", statuses).fetchall()
        return [dict(r) for r in rows]

    # ---------- positions ----------
    def open_position(self, **fields: Any) -> int:
        cols = ", ".join(fields)
        marks = ", ".join("?" for _ in fields)
        cur = self.conn.execute(f"INSERT INTO positions({cols}) VALUES({marks})", tuple(fields.values()))
        return int(cur.lastrowid)

    def update_position(self, pos_id: int, **fields: Any) -> None:
        cols = ", ".join(f"{k}=?" for k in fields)
        self.conn.execute(f"UPDATE positions SET {cols} WHERE id=?", (*fields.values(), pos_id))

    def get_open_positions(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM positions WHERE status='OPEN' ORDER BY id").fetchall()
        return [dict(r) for r in rows]

    def get_closed_positions(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM positions WHERE status='CLOSED' ORDER BY exit_time").fetchall()
        return [dict(r) for r in rows]

    def get_position(self, pos_id: int) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM positions WHERE id=?", (pos_id,)).fetchone()
        return dict(row) if row else None

    def position_by_entry_client_id(self, client_id: str) -> Optional[Dict[str, Any]]:
        row = self.conn.execute("SELECT * FROM positions WHERE entry_client_id=?", (client_id,)).fetchone()
        return dict(row) if row else None

    # ---------- equity ----------
    def add_equity_snapshot(self, ts: float, equity: float, cash: float, open_positions: int,
                            prices: Dict[str, float]) -> None:
        self.conn.execute("INSERT INTO equity(ts,equity,cash,open_positions,prices) VALUES(?,?,?,?,?)",
                          (ts, equity, cash, open_positions, json.dumps(prices)))

    def get_equity_snapshots(self) -> List[Dict[str, Any]]:
        rows = self.conn.execute("SELECT * FROM equity ORDER BY ts").fetchall()
        return [dict(r) for r in rows]
