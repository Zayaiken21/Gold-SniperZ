"""New York time (Eastern, with daylight saving). Every session, daily limit and on-screen time uses this clock."""
from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

NY = ZoneInfo("America/New_York")


def ny_datetime(ts: float) -> datetime:
    """The New York local time for a unix timestamp."""
    return datetime.fromtimestamp(ts, tz=NY)


def ny_clock(ts: float) -> str:
    """HH:MM:SS in New York time, for on-screen stamps."""
    return ny_datetime(ts).strftime("%H:%M:%S")
