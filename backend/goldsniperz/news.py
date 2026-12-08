"""News sources with per-source call limits, and a high-impact news filter.

Sources are plain JSON entries in a file (see news_sources.example.json), so a new news API
is added by editing the file, not the code. Each source has its own budget:
  max_calls_per_minute / max_calls_per_day   null means unlimited (the provider's own
                                              terms still apply: check them before setting it)

API keys are read from the environment variable named in `api_key_env`. They are never
returned by the API and never written to logs or the audit trail.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import urllib.request
from collections import deque
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Callable, Optional

log = logging.getLogger("goldsniperz.news")
IMPACTS = ("LOW", "MEDIUM", "HIGH")


@dataclass
class NewsItem:
    title: str
    source: str
    time: float
    impact: str
    currency: str


@dataclass
class SourceConfig:
    name: str
    url: str                       # may contain {key}, replaced from api_key_env
    api_key_env: str | None = None
    items_path: str = ""           # dotted path to the list of events in the JSON reply, "" = top level
    title: str = "title"
    time: str = "time"
    impact: str = "impact"
    currency: str = "currency"
    poll_seconds: float = 600.0
    max_calls_per_minute: int | None = 1
    max_calls_per_day: int | None = None
    enabled: bool = True
    disabled_reason: str = ""


class CallBudget:
    """Sliding windows for one source. None means no limit."""

    def __init__(self, per_minute: int | None, per_day: int | None, clock: Callable[[], float]):
        self.per_minute = per_minute
        self.per_day = per_day
        self.clock = clock
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        now = self.clock()
        with self._lock:
            while self._calls and now - self._calls[0] > 86400:
                self._calls.popleft()
            if self.per_day is not None and sum(1 for t in self._calls) >= self.per_day:
                return False
            if self.per_minute is not None and sum(1 for t in self._calls if now - t <= 60) >= self.per_minute:
                return False
            self._calls.append(now)
            return True


def load_sources(path: Path, environ=None) -> list[SourceConfig]:
    """Read the source list. A missing key disables that source with a clear reason."""
    if not path.is_file():
        return []
    environ = environ if environ is not None else os.environ
    raw = json.loads(path.read_text(encoding="utf-8"))
    out: list[SourceConfig] = []
    for entry in raw:
        cfg = SourceConfig(**entry)
        if cfg.api_key_env:
            key = environ.get(cfg.api_key_env, "")
            if not key:
                cfg.enabled = False
                cfg.disabled_reason = f"{cfg.api_key_env} is not set"
            else:
                cfg.url = cfg.url.replace("{key}", key)
        out.append(cfg)
    return out


def _dig(payload, dotted: str):
    if not dotted:
        return payload
    for part in dotted.split("."):
        payload = payload[part]
    return payload


def _parse_time(value) -> float | None:
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str) and value:
        try:
            return float(value)
        except ValueError:
            try:
                return datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp()
            except ValueError:
                return None
    return None


def parse_items(payload, cfg: SourceConfig) -> list[NewsItem]:
    events = _dig(payload, cfg.items_path)
    if not isinstance(events, list):
        return []
    items = []
    for ev in events:
        if not isinstance(ev, dict):
            continue
        t = _parse_time(ev.get(cfg.time))
        title = str(ev.get(cfg.title, "")).strip()[:200]
        impact = str(ev.get(cfg.impact, "LOW")).upper()
        if t is None or not title:
            continue
        if impact not in IMPACTS:
            impact = "LOW"
        items.append(NewsItem(title=title, source=cfg.name, time=t, impact=impact,
                              currency=str(ev.get(cfg.currency, "")).upper()[:3]))
    return items


def _http_get(url: str) -> str:
    with urllib.request.urlopen(url, timeout=10) as resp:  # noqa: S310 - URLs come from the operator's file
        return resp.read().decode("utf-8", errors="replace")


class NewsService:
    def __init__(self, sources: list[SourceConfig], fetch: Callable[[str], str] | None = None,
                 clock: Callable[[], float] = time.time, max_items: int = 1000):
        self.sources = sources
        self.fetch = fetch or _http_get
        self.clock = clock
        self.max_items = max_items
        self.items: list[NewsItem] = []
        self.status: dict[str, dict] = {}
        self._next_poll: dict[str, float] = {}
        self._budgets = {s.name: CallBudget(s.max_calls_per_minute, s.max_calls_per_day, clock) for s in sources}
        self._lock = threading.Lock()

    def poll_due(self) -> dict:
        """Fetch every enabled source that is due and within its call budget."""
        now = self.clock()
        result = {}
        for s in self.sources:
            st = self.status.setdefault(s.name, {"enabled": s.enabled, "last_error": "", "fetched": 0,
                                                 "skipped_rate_limit": 0})
            if not s.enabled:
                st["last_error"] = s.disabled_reason
                result[s.name] = "disabled"
                continue
            if self._next_poll.get(s.name, 0) > now:
                result[s.name] = "not_due"
                continue
            if not self._budgets[s.name].allow():
                st["skipped_rate_limit"] += 1
                result[s.name] = "rate_limited"
                continue
            self._next_poll[s.name] = now + s.poll_seconds
            try:
                payload = json.loads(self.fetch(s.url))
                parsed = parse_items(payload, s)
                with self._lock:
                    self.items.extend(parsed)
                    self.items.sort(key=lambda i: i.time)
                    del self.items[:-self.max_items]
                st.update({"last_error": "", "fetched": st["fetched"] + 1, "last_success": now})
                result[s.name] = f"ok:{len(parsed)}"
            except Exception as exc:  # the key lives in the URL, so only the exception type is reported
                st["last_error"] = type(exc).__name__
                log.warning("news source %s failed: %s", s.name, type(exc).__name__)
                result[s.name] = "error"
        return result

    def currencies_for(self, symbol: str) -> set[str]:
        sym = symbol.upper()
        if len(sym) == 6:
            return {sym[:3], sym[3:]}
        if sym.startswith("XAU"):
            return {"USD", "XAU"}
        return set()  # unknown mapping: the filter applies to every currency to stay safe

    def blocked(self, symbol: str, now: float | None = None, minutes_before: float = 15,
                minutes_after: float = 15) -> Optional[NewsItem]:
        """A HIGH-impact item for this symbol's currencies inside the window, or None."""
        now = self.clock() if now is None else now
        wanted = self.currencies_for(symbol)
        with self._lock:
            for item in self.items:
                if item.impact != "HIGH":
                    continue
                if wanted and item.currency and item.currency not in wanted:
                    continue
                if -minutes_after * 60 <= item.time - now <= minutes_before * 60:
                    return item
        return None

    def public_status(self) -> list[dict]:
        """Source names and health only. No URLs, no keys."""
        out = []
        for s in self.sources:
            st = self.status.get(s.name, {})
            out.append({"name": s.name, "enabled": s.enabled,
                        "disabled_reason": s.disabled_reason if not s.enabled else "",
                        "fetched": st.get("fetched", 0), "skipped_rate_limit": st.get("skipped_rate_limit", 0),
                        "last_error": st.get("last_error", ""),
                        "max_calls_per_minute": s.max_calls_per_minute, "max_calls_per_day": s.max_calls_per_day})
        return out
