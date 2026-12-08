"""Runtime configuration.

Secrets (API token, MT5 credentials) are read only from environment variables.
They are never returned by any API endpoint and never written to the audit log.
"""
from __future__ import annotations

import os
from dataclasses import dataclass

ANALYSIS_ONLY = "ANALYSIS_ONLY"
PAPER = "PAPER"
LIVE = "LIVE"
MODES = (ANALYSIS_ONLY, PAPER, LIVE)
# The process may only *start* in these modes. LIVE must be reached explicitly.
STARTUP_MODES = (ANALYSIS_ONLY, PAPER)

DEFAULT_WATCHLIST = ("XAUUSD", "NAS100", "US500", "EURUSD", "GBPUSD", "BTCUSD")


def _bool(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


def _list(name: str, default: tuple = ()) -> tuple:
    raw = os.getenv(name)
    if not raw:
        return tuple(default)
    return tuple(part.strip() for part in raw.split(",") if part.strip())


@dataclass(frozen=True)
class Settings:
    api_token: str
    cors_origins: tuple
    startup_mode: str
    allow_live_trading: bool
    db_path: str
    authorization_minutes_max: int
    watchlist: tuple
    allowed_account_logins: tuple
    mt5_path: str | None
    mt5_login: int | None
    mt5_password: str | None
    mt5_server: str | None
    quote_max_age_seconds: float
    signal_max_age_seconds: float

    @classmethod
    def from_env(cls) -> "Settings":
        token = os.getenv("NT369_API_TOKEN", "")
        if len(token) < 24:
            raise RuntimeError("NT369_API_TOKEN must be set to at least 24 characters.")

        startup_mode = os.getenv("NT369_STARTUP_MODE", ANALYSIS_ONLY).strip().upper()
        if startup_mode not in STARTUP_MODES:
            raise RuntimeError(
                f"NT369_STARTUP_MODE must be one of {STARTUP_MODES}; live trading cannot be the startup mode."
            )

        login_raw = os.getenv("MT5_LOGIN")
        return cls(
            api_token=token,
            cors_origins=_list("NT369_CORS_ORIGINS", ("http://localhost:8080",)),
            startup_mode=startup_mode,
            allow_live_trading=_bool("NT369_ALLOW_LIVE_TRADING", False),
            db_path=os.getenv("NT369_DB_PATH", "neurotrader.sqlite3"),
            authorization_minutes_max=int(os.getenv("NT369_AUTH_MINUTES_MAX", "60")),
            watchlist=_list("NT369_WATCHLIST", DEFAULT_WATCHLIST),
            allowed_account_logins=_list("NT369_ALLOWED_LOGINS", ()),
            mt5_path=os.getenv("MT5_PATH") or None,
            mt5_login=int(login_raw) if login_raw else None,
            mt5_password=os.getenv("MT5_PASSWORD") or None,
            mt5_server=os.getenv("MT5_SERVER") or None,
            quote_max_age_seconds=float(os.getenv("NT369_QUOTE_MAX_AGE", "10")),
            signal_max_age_seconds=float(os.getenv("NT369_SIGNAL_MAX_AGE", "300")),
        )
