"""Per-user trade relay.

Users place trade intents from the website. An intent is queued on the host and
delivered only to that user's own device, which runs MetaTrader 5 with the user's
own login. The host never receives, stores or forwards broker passwords, and it
never executes another user's trade itself.

Intent lifecycle:
  QUEUED   -> LEASED    picked up by the user's device (delivered exactly once)
  QUEUED   -> EXPIRED   nobody picked it up in time (never delivered later)
  LEASED   -> EXECUTED | REJECTED   reported back by the device
  LEASED   -> UNKNOWN   device went silent; it is NEVER resent, the user checks MT5 history

Stored: email, salted PBKDF2 password hash, hashed session and device keys, orders.
Never stored: broker logins or passwords of any kind.
"""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
import sqlite3
import threading
import time
import uuid
from collections import defaultdict, deque
from dataclasses import dataclass
from typing import Callable, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,190}\.[^@\s]{2,24}$")
SYMBOL_RE = r"^[A-Za-z0-9.]{3,12}$"
PBKDF2_ITERATIONS = 310_000
_DUMMY_SALT = b"\x00" * 16

SCHEMA = """
CREATE TABLE IF NOT EXISTS relay_users (
  id TEXT PRIMARY KEY,
  email TEXT UNIQUE NOT NULL,
  salt BLOB NOT NULL,
  pw_hash BLOB NOT NULL,
  paused INTEGER NOT NULL DEFAULT 0,
  created REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS relay_sessions (
  token_hash TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  expires REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS relay_devices (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  name TEXT NOT NULL,
  key_hash TEXT UNIQUE NOT NULL,
  created REAL NOT NULL,
  last_seen REAL,
  revoked INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS relay_orders (
  id TEXT PRIMARY KEY,
  user_id TEXT NOT NULL,
  idem_key TEXT NOT NULL,
  symbol TEXT NOT NULL,
  side TEXT NOT NULL,
  volume REAL NOT NULL,
  stop_loss REAL NOT NULL,
  take_profit REAL NOT NULL,
  status TEXT NOT NULL,
  device_id TEXT,
  created REAL NOT NULL,
  expires REAL,
  leased_until REAL,
  updated REAL NOT NULL,
  ticket INTEGER,
  fill_price REAL,
  message TEXT NOT NULL DEFAULT '',
  UNIQUE(user_id, idem_key)
);
CREATE TABLE IF NOT EXISTS relay_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  user_id TEXT,
  event TEXT NOT NULL,
  detail TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS relay_kv (
  key TEXT PRIMARY KEY,
  value TEXT NOT NULL
);
"""


@dataclass
class RelayLimits:
    max_volume: float = 0.50          # lots per order
    max_open_orders: int = 3          # queued or leased at the same time, per user
    orders_per_minute: int = 10       # per user
    max_devices: int = 5              # active device keys per user
    device_online_seconds: float = 30.0
    queue_seconds: float = 90.0       # an unpicked order expires after this
    lease_seconds: float = 45.0       # after this without a report the order becomes UNKNOWN
    session_hours: float = 12.0


class RelayDenied(Exception):
    """Refused by policy (HTTP 403)."""


class RelayUnavailable(Exception):
    """Cannot take the order right now, e.g. no device online (HTTP 409)."""


class RelayRateLimited(Exception):
    """Too many requests (HTTP 429)."""


def _sha(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _order_view(row: sqlite3.Row) -> dict:
    return {
        "id": row["id"], "symbol": row["symbol"], "side": row["side"], "volume": row["volume"],
        "stop_loss": row["stop_loss"], "take_profit": row["take_profit"], "status": row["status"],
        "created": row["created"], "updated": row["updated"], "ticket": row["ticket"],
        "fill_price": row["fill_price"], "message": row["message"],
    }


def _device_view(row: sqlite3.Row) -> dict:
    # Only what the device needs to place the order. No user details.
    return {
        "id": row["id"], "symbol": row["symbol"], "side": row["side"], "volume": row["volume"],
        "stop_loss": row["stop_loss"], "take_profit": row["take_profit"], "created": row["created"],
    }


class RelayStore:
    def __init__(self, path: str, limits: RelayLimits | None = None,
                 clock: Callable[[], float] = time.time, pbkdf2_iterations: int = PBKDF2_ITERATIONS):
        self.limits = limits or RelayLimits()
        self.clock = clock
        self.pbkdf2_iterations = pbkdf2_iterations
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(path, check_same_thread=False, isolation_level=None, timeout=10)
        self._conn.row_factory = sqlite3.Row
        self._conn.executescript(SCHEMA)

    # ------------------------------------------------------------ helpers
    def _now(self) -> float:
        return self.clock()

    def _derive(self, password: str, salt: bytes) -> bytes:
        return hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, self.pbkdf2_iterations)

    def _event(self, user_id: Optional[str], event: str, detail: str = "") -> None:
        # Events never contain emails, keys, passwords or broker details.
        self._conn.execute("INSERT INTO relay_events(ts, user_id, event, detail) VALUES (?,?,?,?)",
                           (self._now(), user_id, event, detail[:200]))

    # ------------------------------------------------------------ accounts
    def register(self, email: str, password: str) -> str:
        email = (email or "").strip().lower()
        if len(email) > 254 or not EMAIL_RE.match(email):
            raise ValueError("Enter a valid email address.")
        if not (12 <= len(password) <= 128):
            raise ValueError("Password must be 12 to 128 characters.")
        salt = secrets.token_bytes(16)
        user_id = uuid.uuid4().hex
        with self._lock:
            try:
                self._conn.execute(
                    "INSERT INTO relay_users(id, email, salt, pw_hash, created) VALUES (?,?,?,?,?)",
                    (user_id, email, salt, self._derive(password, salt), self._now()))
            except sqlite3.IntegrityError:
                # Same message for taken and invalid details, so emails cannot be probed.
                raise ValueError("Could not create an account with those details.")
            self._event(user_id, "account_created")
        return user_id

    def login(self, email: str, password: str) -> str:
        email = (email or "").strip().lower()
        with self._lock:
            row = self._conn.execute("SELECT id, salt, pw_hash FROM relay_users WHERE email=?",
                                     (email,)).fetchone()
            if row is None:
                self._derive(password, _DUMMY_SALT)  # equalise timing with a real check
                raise PermissionError("Invalid email or password.")
            if not hmac.compare_digest(self._derive(password, row["salt"]), row["pw_hash"]):
                self._event(row["id"], "login_failed")
                raise PermissionError("Invalid email or password.")
            token = secrets.token_urlsafe(32)
            expires = self._now() + self.limits.session_hours * 3600
            self._conn.execute("INSERT INTO relay_sessions(token_hash, user_id, expires) VALUES (?,?,?)",
                               (_sha(token), row["id"], expires))
            self._event(row["id"], "login")
            return token

    def user_for_session(self, token: str) -> Optional[str]:
        with self._lock:
            row = self._conn.execute("SELECT user_id, expires FROM relay_sessions WHERE token_hash=?",
                                     (_sha(token),)).fetchone()
            if row is None or row["expires"] < self._now():
                return None
            return row["user_id"]

    def logout(self, token: str) -> None:
        with self._lock:
            self._conn.execute("DELETE FROM relay_sessions WHERE token_hash=?", (_sha(token),))

    def user_info(self, user_id: str) -> dict:
        with self._lock:
            row = self._conn.execute("SELECT email, paused FROM relay_users WHERE id=?", (user_id,)).fetchone()
            return {"email": row["email"], "paused": bool(row["paused"])}

    def set_paused(self, user_id: str, flag: bool) -> None:
        with self._lock:
            self._conn.execute("UPDATE relay_users SET paused=? WHERE id=?", (1 if flag else 0, user_id))
            self._event(user_id, "relay_paused" if flag else "relay_resumed")

    def _user_paused(self, user_id: str) -> bool:
        row = self._conn.execute("SELECT paused FROM relay_users WHERE id=?", (user_id,)).fetchone()
        return bool(row and row["paused"])

    # ------------------------------------------------------------ devices
    def create_device(self, user_id: str, name: str) -> tuple[str, str]:
        name = (name or "").strip()[:40] or "My computer"
        with self._lock:
            count = self._conn.execute(
                "SELECT COUNT(*) FROM relay_devices WHERE user_id=? AND revoked=0", (user_id,)).fetchone()[0]
            if count >= self.limits.max_devices:
                raise RelayDenied("Device limit reached. Remove an old device first.")
            device_id = uuid.uuid4().hex
            key = "gsz_" + secrets.token_urlsafe(32)
            self._conn.execute(
                "INSERT INTO relay_devices(id, user_id, name, key_hash, created, last_seen, revoked) "
                "VALUES (?,?,?,?,?,NULL,0)", (device_id, user_id, name, _sha(key), self._now()))
            self._event(user_id, "device_created")
            return device_id, key

    def device_for_key(self, key: str) -> Optional[dict]:
        with self._lock:
            row = self._conn.execute("SELECT id, user_id FROM relay_devices WHERE key_hash=? AND revoked=0",
                                     (_sha(key),)).fetchone()
            return {"id": row["id"], "user_id": row["user_id"]} if row else None

    def touch_device(self, device_id: str) -> None:
        with self._lock:
            self._conn.execute("UPDATE relay_devices SET last_seen=? WHERE id=?", (self._now(), device_id))

    def list_devices(self, user_id: str) -> list[dict]:
        with self._lock:
            rows = self._conn.execute(
                "SELECT id, name, created, last_seen FROM relay_devices WHERE user_id=? AND revoked=0 "
                "ORDER BY created DESC", (user_id,)).fetchall()
            now = self._now()
            return [{"id": r["id"], "name": r["name"], "created": r["created"], "last_seen": r["last_seen"],
                     "online": bool(r["last_seen"] and now - r["last_seen"] <= self.limits.device_online_seconds)}
                    for r in rows]

    def revoke_device(self, user_id: str, device_id: str) -> bool:
        with self._lock:
            cur = self._conn.execute("UPDATE relay_devices SET revoked=1 WHERE id=? AND user_id=?",
                                     (device_id, user_id))
            if cur.rowcount:
                self._event(user_id, "device_revoked")
            return cur.rowcount > 0

    def device_online(self, user_id: str) -> bool:
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM relay_devices WHERE user_id=? AND revoked=0 AND last_seen >= ? LIMIT 1",
                (user_id, self._now() - self.limits.device_online_seconds)).fetchone()
            return row is not None

    # ------------------------------------------------------------ operator switch
    def set_halted(self, flag: bool) -> None:
        with self._lock:
            self._conn.execute("INSERT OR REPLACE INTO relay_kv(key, value) VALUES ('halted', ?)",
                               ("1" if flag else "0",))
            self._event(None, "relay_halt_changed", "halted" if flag else "resumed")

    def is_halted(self) -> bool:
        with self._lock:
            row = self._conn.execute("SELECT value FROM relay_kv WHERE key='halted'").fetchone()
            return bool(row and row["value"] == "1")

    # ------------------------------------------------------------ orders
    def _expire_stale(self) -> None:
        now = self._now()
        self._conn.execute("UPDATE relay_orders SET status='EXPIRED', updated=? "
                           "WHERE status='QUEUED' AND expires < ?", (now, now))
        self._conn.execute("UPDATE relay_orders SET status='UNKNOWN', updated=?, "
                           "message='Device did not report back. Check MT5 history before sending again.' "
                           "WHERE status='LEASED' AND leased_until < ?", (now, now))

    def create_order(self, user_id: str, idem_key: str, symbol: str, side: str,
                     volume: float, stop_loss: float, take_profit: float) -> dict:
        with self._lock:
            existing = self._conn.execute("SELECT * FROM relay_orders WHERE user_id=? AND idem_key=?",
                                          (user_id, idem_key)).fetchone()
            if existing is not None:
                return _order_view(existing)  # replay: same request, same order, nothing new queued
            if self.is_halted():
                raise RelayDenied("Trading relay is paused by the operator.")
            if self._user_paused(user_id):
                raise RelayDenied("You paused your device relay. Resume it to send orders.")
            if not (0 < volume <= self.limits.max_volume):
                raise ValueError(f"Volume must be above 0 and at most {self.limits.max_volume} lots.")
            if side == "BUY" and not stop_loss < take_profit:
                raise ValueError("For a BUY, the stop-loss must be below the take-profit.")
            if side == "SELL" and not stop_loss > take_profit:
                raise ValueError("For a SELL, the stop-loss must be above the take-profit.")

            now = self._now()
            recent = self._conn.execute("SELECT COUNT(*) FROM relay_orders WHERE user_id=? AND created >= ?",
                                        (user_id, now - 60)).fetchone()[0]
            if recent >= self.limits.orders_per_minute:
                raise RelayRateLimited("Too many orders. Wait a minute and try again.")
            pending = self._conn.execute(
                "SELECT COUNT(*) FROM relay_orders WHERE user_id=? AND status IN ('QUEUED','LEASED')",
                (user_id,)).fetchone()[0]
            if pending >= self.limits.max_open_orders:
                raise RelayDenied("Too many orders are still pending. Wait for them to finish.")
            if not self.device_online(user_id):
                raise RelayUnavailable("Your computer is offline. Open MetaTrader 5 with the "
                                       "Gold SniperZ relay running on it, then try again.")

            order_id = uuid.uuid4().hex
            self._conn.execute(
                "INSERT INTO relay_orders(id, user_id, idem_key, symbol, side, volume, stop_loss, take_profit, "
                "status, device_id, created, expires, leased_until, updated) "
                "VALUES (?,?,?,?,?,?,?,?,'QUEUED',NULL,?,?,NULL,?)",
                (order_id, user_id, idem_key, symbol, side, volume, stop_loss, take_profit,
                 now, now + self.limits.queue_seconds, now))
            self._event(user_id, "order_queued", order_id)
            row = self._conn.execute("SELECT * FROM relay_orders WHERE id=?", (order_id,)).fetchone()
            return _order_view(row)

    def lease_next(self, device_id: str, user_id: str) -> Optional[dict]:
        """Hand the oldest queued order of this user to this device, exactly once."""
        with self._lock:
            self._expire_stale()
            if self.is_halted() or self._user_paused(user_id):
                return None
            row = self._conn.execute(
                "SELECT * FROM relay_orders WHERE user_id=? AND status='QUEUED' ORDER BY created ASC LIMIT 1",
                (user_id,)).fetchone()
            if row is None:
                return None
            now = self._now()
            cur = self._conn.execute(
                "UPDATE relay_orders SET status='LEASED', device_id=?, leased_until=?, updated=? "
                "WHERE id=? AND status='QUEUED'",
                (device_id, now + self.limits.lease_seconds, now, row["id"]))
            if cur.rowcount != 1:
                return None
            self._event(user_id, "order_leased", row["id"])
            leased = self._conn.execute("SELECT * FROM relay_orders WHERE id=?", (row["id"],)).fetchone()
            return _device_view(leased)

    def report(self, device_id: str, order_id: str, status: str, ticket: Optional[int],
               fill_price: Optional[float], message: str) -> dict:
        with self._lock:
            row = self._conn.execute("SELECT * FROM relay_orders WHERE id=?", (order_id,)).fetchone()
            if row is None or row["device_id"] != device_id:
                raise RelayDenied("That order is not assigned to this device.")
            if row["status"] not in ("LEASED", "UNKNOWN"):
                return _order_view(row)  # already final: duplicate reports change nothing
            now = self._now()
            self._conn.execute(
                "UPDATE relay_orders SET status=?, ticket=?, fill_price=?, message=?, updated=? WHERE id=?",
                (status, ticket, fill_price, (message or "")[:200], now, order_id))
            self._event(row["user_id"], "order_" + status.lower(), order_id)
            return _order_view(self._conn.execute("SELECT * FROM relay_orders WHERE id=?",
                                                  (order_id,)).fetchone())

    def list_orders(self, user_id: str, limit: int = 50) -> list[dict]:
        with self._lock:
            self._expire_stale()
            rows = self._conn.execute("SELECT * FROM relay_orders WHERE user_id=? ORDER BY created DESC LIMIT ?",
                                      (user_id, limit)).fetchall()
            return [_order_view(r) for r in rows]


# ---------------------------------------------------------------- HTTP layer
class SlidingWindow:
    """Simple per-key rate limit: at most `per_minute` events in any 60 seconds."""

    def __init__(self, per_minute: int):
        self.per_minute = per_minute
        self._hits: dict[str, deque] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> bool:
        now = time.monotonic()
        with self._lock:
            hits = self._hits[key]
            while hits and now - hits[0] > 60:
                hits.popleft()
            if len(hits) >= self.per_minute:
                return False
            hits.append(now)
            return True


class _Strict(BaseModel):
    # Unknown fields are rejected, so nothing like a broker password can slip into a request.
    model_config = ConfigDict(extra="forbid")


class RegisterBody(_Strict):
    email: str = Field(max_length=254)
    password: str = Field(min_length=12, max_length=128)


class LoginBody(_Strict):
    email: str = Field(max_length=254)
    password: str = Field(min_length=1, max_length=128)


class DeviceBody(_Strict):
    name: str = Field("", max_length=40)


class PauseBody(_Strict):
    paused: bool


class OrderBody(_Strict):
    symbol: str = Field(pattern=SYMBOL_RE)
    side: Literal["BUY", "SELL"]
    volume: float = Field(gt=0, le=5)
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)

    @field_validator("symbol")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.upper()


class ResultBody(_Strict):
    order_id: str = Field(pattern=r"^[0-9a-f]{32}$")
    status: Literal["EXECUTED", "REJECTED", "UNKNOWN"]
    ticket: Optional[int] = Field(None, ge=0)
    fill_price: Optional[float] = Field(None, gt=0)
    message: str = Field("", max_length=200)


class HaltBody(_Strict):
    halted: bool


def _translate(fn, *args, **kwargs):
    try:
        return fn(*args, **kwargs)
    except RelayDenied as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except RelayUnavailable as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except RelayRateLimited as exc:
        raise HTTPException(status_code=429, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=401, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc))


def _bearer(authorization: str | None) -> str:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Sign in required")
    token = authorization[7:].strip()
    if not token:
        raise HTTPException(status_code=401, detail="Sign in required")
    return token


def mount_relay(app: FastAPI, store: RelayStore, owner_auth) -> None:
    """Attach the relay routes. `owner_auth` is the existing operator-token dependency."""
    auth_window = SlidingWindow(per_minute=10)      # register / login, per client address
    device_window = SlidingWindow(per_minute=90)    # device polling, per device

    def client_ip(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    def session_user(authorization: str | None = Header(default=None)) -> str:
        user_id = store.user_for_session(_bearer(authorization))
        if user_id is None:
            raise HTTPException(status_code=401, detail="Sign in required")
        return user_id

    def device_from(authorization: str | None = Header(default=None)) -> dict:
        device = store.device_for_key(_bearer(authorization))
        if device is None:
            raise HTTPException(status_code=401, detail="Unknown or revoked device key")
        if not device_window.allow(device["id"]):
            raise HTTPException(status_code=429, detail="Polling too fast")
        return device

    @app.post("/api/relay/auth/register", status_code=201)
    def register(body: RegisterBody, request: Request):
        if not auth_window.allow(client_ip(request)):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute.")
        _translate(store.register, body.email, body.password)
        return {"ok": True}

    @app.post("/api/relay/auth/login")
    def login(body: LoginBody, request: Request):
        if not auth_window.allow(client_ip(request)):
            raise HTTPException(status_code=429, detail="Too many attempts. Wait a minute.")
        token = _translate(store.login, body.email, body.password)
        return {"token": token, "expires_in_hours": store.limits.session_hours}

    @app.post("/api/relay/auth/logout")
    def logout(authorization: str | None = Header(default=None)):
        store.logout(_bearer(authorization))
        return {"ok": True}

    @app.get("/api/relay/me")
    def me(user_id: str = Depends(session_user)):
        info = store.user_info(user_id)
        info.update({
            "device_online": store.device_online(user_id),
            "halted": store.is_halted(),
            "devices": store.list_devices(user_id),
            "limits": {"max_volume": store.limits.max_volume, "max_open_orders": store.limits.max_open_orders,
                       "orders_per_minute": store.limits.orders_per_minute},
        })
        return info

    @app.post("/api/relay/devices", status_code=201)
    def create_device(body: DeviceBody, user_id: str = Depends(session_user)):
        device_id, key = _translate(store.create_device, user_id, body.name)
        # The key is shown exactly once. Only its hash is stored.
        return {"id": device_id, "key": key}

    @app.delete("/api/relay/devices/{device_id}")
    def revoke_device(device_id: str, user_id: str = Depends(session_user)):
        if not store.revoke_device(user_id, device_id):
            raise HTTPException(status_code=404, detail="Device not found")
        return {"ok": True}

    @app.post("/api/relay/pause")
    def pause(body: PauseBody, user_id: str = Depends(session_user)):
        store.set_paused(user_id, body.paused)
        return {"paused": body.paused}

    @app.post("/api/relay/orders", status_code=201)
    def create_order(body: OrderBody, user_id: str = Depends(session_user),
                     idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        if not idempotency_key or not (8 <= len(idempotency_key) <= 64):
            raise HTTPException(status_code=400, detail="Idempotency-Key header (8-64 chars) is required")
        return _translate(store.create_order, user_id, idempotency_key, body.symbol, body.side,
                          body.volume, body.stop_loss, body.take_profit)

    @app.get("/api/relay/orders")
    def list_orders(user_id: str = Depends(session_user)):
        return {"orders": store.list_orders(user_id)}

    @app.get("/api/relay/device/next")
    def next_order(format: str = Query("json", pattern="^(json|kv)$"), device: dict = Depends(device_from)):
        store.touch_device(device["id"])
        order = store.lease_next(device["id"], device["user_id"])
        if format == "kv":
            # Plain key=value lines are easy to parse in MQL5 without a JSON library.
            if order is None:
                return PlainTextResponse("NONE")
            return PlainTextResponse("\n".join(f"{k}={v}" for k, v in order.items()))
        return {"order": order}

    @app.post("/api/relay/device/result")
    def device_result(body: ResultBody, device: dict = Depends(device_from)):
        return _translate(store.report, device["id"], body.order_id, body.status,
                          body.ticket, body.fill_price, body.message)

    @app.get("/api/relay/halt", dependencies=[Depends(owner_auth)])
    def get_halt():
        return {"halted": store.is_halted()}

    @app.put("/api/relay/halt", dependencies=[Depends(owner_auth)])
    def put_halt(body: HaltBody):
        store.set_halted(body.halted)
        return {"halted": body.halted}
