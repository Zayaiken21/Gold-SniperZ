"""Runtime configuration.

Secrets (API token, MT5 credentials) are read only from environment variables.
They are never returned by any API endpoint and never written to the audit log.
"""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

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


DEFAULT_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"


def load_env_file(path: Path | None = None) -> list[str]:
    """Load KEY=VALUE lines from a .env file into os.environ.

    Real environment variables always win, so a value set in the shell or the
    service manager is never overridden by the file. Returns the names loaded.
    """
    path = path or Path(os.getenv("GS_ENV_FILE", str(DEFAULT_ENV_FILE)))
    if not path.is_file():
        return []
    loaded = []
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if key and key not in os.environ:
            os.environ[key] = value
            loaded.append(key)
    return loaded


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
    # Broker server clock minus UTC, in seconds (e.g. 7200 for UTC+2). Set in NT369_BROKER_UTC_OFFSET_HOURS.
    broker_utc_offset_seconds: float = 0.0

    @classmethod
    def from_env(cls) -> "Settings":
        load_env_file()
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
            db_path=os.getenv("NT369_DB_PATH", "goldsniperz.sqlite3"),
            authorization_minutes_max=int(os.getenv("NT369_AUTH_MINUTES_MAX", "60")),
            watchlist=_list("NT369_WATCHLIST", DEFAULT_WATCHLIST),
            allowed_account_logins=_list("NT369_ALLOWED_LOGINS", ()),
            mt5_path=os.getenv("MT5_PATH") or None,
            mt5_login=int(login_raw) if login_raw else None,
            mt5_password=os.getenv("MT5_PASSWORD") or None,
            mt5_server=os.getenv("MT5_SERVER") or None,
            quote_max_age_seconds=float(os.getenv("NT369_QUOTE_MAX_AGE", "10")),
            signal_max_age_seconds=float(os.getenv("NT369_SIGNAL_MAX_AGE", "300")),
            broker_utc_offset_seconds=float(os.getenv("NT369_BROKER_UTC_OFFSET_HOURS", "0")) * 3600,
        )
