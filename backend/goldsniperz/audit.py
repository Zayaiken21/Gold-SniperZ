"""Append-only audit log, idempotency store and small key-value state (SQLite).

Account logins are stored only as a salted-free SHA-256 prefix so the log can be
correlated without exposing the login. Credentials are never written here.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import threading
import time
import uuid

SCHEMA = """
CREATE TABLE IF NOT EXISTS audit_events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    op_id TEXT NOT NULL,
    ts REAL NOT NULL,
    event TEXT NOT NULL,
    account_ref TEXT,
    symbol TEXT,
    ticket INTEGER,
    mode TEXT,
    payload TEXT,
    result TEXT,
    reason TEXT
);
CREATE TABLE IF NOT EXISTS idempotency (
    scope TEXT NOT NULL,
    key TEXT NOT NULL,
    response TEXT NOT NULL,
    created_at REAL NOT NULL,
    PRIMARY KEY (scope, key)
);
CREATE TABLE IF NOT EXISTS kv (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS paper_trades (
    ticket INTEGER PRIMARY KEY AUTOINCREMENT,
    symbol TEXT NOT NULL,
    side TEXT NOT NULL,
    volume REAL NOT NULL,
    entry REAL NOT NULL,
    stop_loss REAL NOT NULL,
    take_profit REAL NOT NULL,
    opened_at REAL NOT NULL,
    closed_at REAL,
    exit_price REAL,
    pnl REAL,
    tick_size REAL NOT NULL,
    tick_value REAL NOT NULL
);
"""


def account_ref(login) -> str | None:
    if login is None:
        return None
    return hashlib.sha256(str(login).encode()).hexdigest()[:16]


class AuditLog:
    def __init__(self, path: str):
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)
        self._conn.commit()

    @staticmethod
    def new_op_id() -> str:
        return uuid.uuid4().hex

    def record(
        self,
        event: str,
        *,
        op_id: str | None = None,
        account: str | None = None,
        symbol: str | None = None,
        ticket: int | None = None,
        mode: str | None = None,
        payload: dict | None = None,
        result: str | None = None,
        reason: str | None = None,
    ) -> str:
        op_id = op_id or self.new_op_id()
        with self._lock:
            self._conn.execute(
                "INSERT INTO audit_events (op_id, ts, event, account_ref, symbol, ticket, mode, payload, result, reason)"
                " VALUES (?,?,?,?,?,?,?,?,?,?)",
                (
                    op_id, time.time(), event, account_ref(account), symbol, ticket, mode,
                    json.dumps(payload, default=str) if payload is not None else None,
                    result, reason,
                ),
            )
            self._conn.commit()
        return op_id

    def export(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM audit_events ORDER BY id").fetchall()
        out = []
        for row in rows:
            item = dict(row)
            item["payload"] = json.loads(item["payload"]) if item["payload"] else None
            out.append(item)
        return out

    # --- idempotency -------------------------------------------------------
    def get_response(self, scope: str, key: str) -> dict | None:
        with self._lock:
            row = self._conn.execute(
                "SELECT response FROM idempotency WHERE scope=? AND key=?", (scope, key)
            ).fetchone()
        return json.loads(row["response"]) if row else None

    def store_response(self, scope: str, key: str, response: dict) -> bool:
        """Returns False if the key was already used (duplicate request)."""
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO idempotency (scope, key, response, created_at) VALUES (?,?,?,?)",
                    (scope, key, json.dumps(response, default=str), time.time()),
                )
                self._conn.commit()
                return True
            except sqlite3.IntegrityError:
                return False

    # --- key/value state ---------------------------------------------------
    def kv_get(self, key: str, default: str | None = None) -> str | None:
        with self._lock:
            row = self._conn.execute("SELECT value FROM kv WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def kv_set(self, key: str, value: str) -> None:
        with self._lock:
            self._conn.execute(
                "INSERT INTO kv (key, value) VALUES (?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                (key, value),
            )
            self._conn.commit()

    # --- paper trading -----------------------------------------------------
    def paper_open(self, symbol, side, volume, entry, stop, target, tick_size, tick_value) -> int:
        with self._lock:
            cur = self._conn.execute(
                "INSERT INTO paper_trades (symbol, side, volume, entry, stop_loss, take_profit, opened_at, tick_size, tick_value)"
                " VALUES (?,?,?,?,?,?,?,?,?)",
                (symbol, side, volume, entry, stop, target, time.time(), tick_size, tick_value),
            )
            self._conn.commit()
            return cur.lastrowid

    def paper_open_positions(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute("SELECT * FROM paper_trades WHERE closed_at IS NULL ORDER BY ticket").fetchall()
        return [dict(r) for r in rows]

    def paper_get(self, ticket: int) -> dict | None:
        with self._lock:
            row = self._conn.execute("SELECT * FROM paper_trades WHERE ticket=?", (ticket,)).fetchone()
        return dict(row) if row else None

    def paper_close(self, ticket: int, exit_price: float, pnl: float) -> bool:
        with self._lock:
            cur = self._conn.execute(
                "UPDATE paper_trades SET closed_at=?, exit_price=?, pnl=? WHERE ticket=? AND closed_at IS NULL",
                (time.time(), exit_price, pnl, ticket),
            )
            self._conn.commit()
            return cur.rowcount == 1

    def paper_closed(self) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT * FROM paper_trades WHERE closed_at IS NOT NULL ORDER BY closed_at"
            ).fetchall()
        return [dict(r) for r in rows]
