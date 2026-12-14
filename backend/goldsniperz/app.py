"""FastAPI application: authenticated REST endpoints and a WebSocket event feed."""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import re
import threading
import time
from pathlib import Path
from collections import defaultdict, deque
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, Field, field_validator

from . import config as cfg
from .audit import AuditLog
from .engine import Engine, TradeRequest
from .mt5_adapter import MT5Adapter
from .news import NewsService, load_sources
from .relay import RelayStore, mount_relay
from .risk import RiskLimits

log = logging.getLogger("goldsniperz.api")
SYMBOL_PATTERN = r"^[A-Za-z0-9.]{3,12}$"


# ------------------------------------------------------------------ schemas
class ModeRequest(BaseModel):
    mode: Literal["ANALYSIS_ONLY", "PAPER", "LIVE"]


class AuthorizeRequest(BaseModel):
    confirmation: str = Field(max_length=64)
    minutes: int = Field(15, ge=1, le=1440)


class EmergencyRequest(BaseModel):
    active: bool
    reason: str = Field("", max_length=200)
    confirmation: str = Field("", max_length=64)


class ChartSwitchBody(BaseModel):
    symbol: str = Field(pattern=SYMBOL_PATTERN)


class MarkupBody(BaseModel):
    enabled: bool


class ScannerBody(BaseModel):
    enabled: bool
    symbol: Optional[str] = Field(default=None, pattern=SYMBOL_PATTERN)


class AnalyzeRequest(BaseModel):
    symbol: str = Field(pattern=SYMBOL_PATTERN)
    timeframe: Optional[Literal["M1", "M5", "M15", "M30", "H1", "H4", "D1"]] = None
    quiet: bool = False


class TradeBody(BaseModel):
    symbol: str = Field(pattern=SYMBOL_PATTERN)
    side: Literal["BUY", "SELL"]
    stop_loss: float = Field(gt=0)
    take_profit: float = Field(gt=0)
    risk_pct: Optional[float] = Field(None, gt=0, le=5)
    deviation_points: int = Field(10, ge=0, le=500)

    @field_validator("symbol")
    @classmethod
    def upper(cls, v: str) -> str:
        return v.upper()


class CloseBody(BaseModel):
    ticket: int = Field(gt=0)
    volume: Optional[float] = Field(None, gt=0)
    deviation_points: int = Field(10, ge=0, le=500)


class RiskUpdate(BaseModel):
    updates: dict


class StrategyUpdate(BaseModel):
    enabled: list[str]


class RateLimiter:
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


def create_app(settings: cfg.Settings | None = None, adapter=None, audit: AuditLog | None = None,
               start_background: bool = True, relay_store: RelayStore | None = None) -> FastAPI:
    settings = settings or cfg.Settings.from_env()
    audit = audit or AuditLog(settings.db_path)
    relay_store = relay_store or RelayStore(settings.db_path)
    adapter = adapter or MT5Adapter(settings)
    news_path = Path(os.getenv("NT369_NEWS_SOURCES", str(Path(__file__).resolve().parent.parent / "news_sources.json")))
    news = NewsService(load_sources(news_path))
    engine = Engine(settings, adapter, audit, limits=None, news=news)
    if start_background:
        # A restart always opens on the default pair, not the last one traded: send the MT5 chart back to XAUUSD.
        try:
            engine.chart.switch("XAUUSD")
        except Exception:
            logging.getLogger("goldsniperz").warning("Could not send the default chart switch at startup")
    limiter = RateLimiter(per_minute=30)
    # Analysis and chart requests run every few seconds while the scanner is on. They get their own
    # limit so they cannot starve the trade limit or the chart updates.
    chart_limiter = RateLimiter(per_minute=600)

    app = FastAPI(title="Gold SniperZ API", version="0.2.0", docs_url=None, redoc_url=None)
    app.state.engine = engine

    # Catch unexpected errors here, inside CORS, so the browser gets a readable JSON error with the
    # CORS headers. Without this, a server error shows in the dashboard as "could not reach".
    from starlette.middleware.base import BaseHTTPMiddleware
    from starlette.responses import JSONResponse

    class CatchAllErrors(BaseHTTPMiddleware):
        async def dispatch(self, request, call_next):
            try:
                return await call_next(request)
            except Exception:
                log.exception("unhandled error on %s %s", request.method, request.url.path)
                return JSONResponse({"detail": "The backend hit an error. Check host.log on the PC."},
                                    status_code=500)

    app.add_middleware(CatchAllErrors)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=list(settings.cors_origins),
        allow_methods=["GET", "POST", "PUT", "DELETE"],
        allow_headers=["Authorization", "Idempotency-Key", "Content-Type"],
        allow_credentials=False,
    )

    def auth(authorization: str | None = Header(default=None)) -> None:
        expected = f"Bearer {settings.api_token}"
        if authorization is None or not hmac.compare_digest(authorization, expected):
            raise HTTPException(status_code=401, detail="Missing or invalid token")

    def write_guard(request: Request, _: None = Depends(auth)) -> None:
        client = request.client.host if request.client else "unknown"
        if not limiter.allow(client):
            raise HTTPException(status_code=429, detail="Rate limit exceeded")

    def analysis_guard(request: Request, _: None = Depends(auth)) -> None:
        client = request.client.host if request.client else "unknown"
        if not chart_limiter.allow(client):
            raise HTTPException(status_code=429, detail="Too many analysis requests; slow down for a moment.")

    def idem_key(value: str | None) -> str:
        if not value or not (8 <= len(value) <= 64):
            raise HTTPException(status_code=400, detail="Idempotency-Key header (8-64 chars) is required")
        return value

    def mapped(fn, *args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except PermissionError as exc:
            raise HTTPException(status_code=403, detail=str(exc))
        except ValueError as exc:
            raise HTTPException(status_code=422, detail=str(exc))

    # ---------------------------------------------------------- public
    @app.get("/api/health")
    def health():
        return {"ok": True, "service": "gold-sniperz", "time": time.time()}

    # ---------------------------------------------------------- read-only
    @app.get("/api/status", dependencies=[Depends(auth)])
    def status():
        return engine.status()

    @app.get("/api/account", dependencies=[Depends(auth)])
    def account():
        acct = adapter.account_info() if adapter.connected else None
        return {"available": acct is not None, "account": acct, "connection": adapter.status,
                "reason": None if acct else (adapter.error or "MT5 disconnected")}

    @app.get("/api/market/watchlist", dependencies=[Depends(auth)])
    def watchlist():
        return {"symbols": engine.watchlist()}

    @app.get("/api/market/{symbol}", dependencies=[Depends(auth)])
    def market(symbol: str, timeframe: str = Query("M15", pattern="^(M1|M5|M15|M30|H1|H4|D1)$"),
               count: int = Query(200, ge=10, le=1000)):
        return engine.market(symbol.upper(), timeframe, count)

    @app.get("/api/positions", dependencies=[Depends(auth)])
    def positions():
        return engine.positions()

    @app.get("/api/orders", dependencies=[Depends(auth)])
    def orders():
        return {"orders": engine.orders(), "live_available": adapter.connected}

    @app.get("/api/history", dependencies=[Depends(auth)])
    def history(days: int = Query(30, ge=1, le=365)):
        return engine.history(days)

    @app.get("/api/performance", dependencies=[Depends(auth)])
    def performance():
        return engine.performance()

    @app.get("/api/agent/activity", dependencies=[Depends(auth)])
    def activity(since: int = Query(0, ge=0)):
        return {"events": engine.events_since(since)}

    @app.get("/api/agent/checklist", dependencies=[Depends(auth)])
    def checklist():
        return engine.checklist()

    @app.get("/api/risk/limits", dependencies=[Depends(auth)])
    def get_limits():
        return engine.limits.to_dict()

    @app.get("/api/strategy", dependencies=[Depends(auth)])
    def get_strategy():
        return engine.strategy()

    @app.get("/api/audit/export", dependencies=[Depends(auth)])
    def export_audit():
        return {"exported_at": time.time(), "events": audit.export()}

    # ---------------------------------------------------------- analysis & config
    @app.post("/api/agent/analyze", dependencies=[Depends(analysis_guard)])
    def analyze(body: AnalyzeRequest):
        return engine.analyze(body.symbol.upper(), body.timeframe, quiet=body.quiet)

    @app.post("/api/agent/scalp", dependencies=[Depends(analysis_guard)])
    def scalp(body: AnalyzeRequest):
        return engine.scalp(body.symbol.upper(), quiet=body.quiet)

    @app.get("/api/agent/narration", dependencies=[Depends(auth)])
    def narration():
        return engine.narration()

    @app.get("/api/agent/scanner", dependencies=[Depends(auth)])
    def scanner_status():
        return engine.scanner_status()

    @app.get("/api/agent/chart-status", dependencies=[Depends(auth)])
    def chart_status():
        return engine.chart_status()

    @app.post("/api/agent/chart-switch", dependencies=[Depends(analysis_guard)])
    def chart_switch(body: ChartSwitchBody):
        return engine.chart_switch(body.symbol.upper())

    @app.post("/api/agent/markup", dependencies=[Depends(analysis_guard)])
    def markup(body: MarkupBody):
        return engine.set_markup(body.enabled)

    @app.post("/api/agent/scanner", dependencies=[Depends(write_guard)])
    def scanner_set(body: ScannerBody):
        return engine.scanner_set(body.enabled, body.symbol)

    @app.post("/api/agent/mode", dependencies=[Depends(write_guard)])
    def set_mode(body: ModeRequest):
        return mapped(engine.set_mode, body.mode)

    @app.post("/api/agent/authorize", dependencies=[Depends(write_guard)])
    def authorize(body: AuthorizeRequest):
        return mapped(engine.authorize_live, body.confirmation, body.minutes)

    @app.put("/api/risk/limits", dependencies=[Depends(write_guard)])
    def put_limits(body: RiskUpdate):
        try:
            engine.limits.update(body.updates)
            engine.save_limits()
        except (ValueError, KeyError, TypeError) as exc:
            raise HTTPException(status_code=422, detail=str(exc))
        audit.record("risk_limits_changed", result="updated", payload=engine.limits.to_dict())
        return engine.limits.to_dict()

    @app.put("/api/strategy", dependencies=[Depends(write_guard)])
    def put_strategy(body: StrategyUpdate):
        return mapped(engine.set_strategy, body.enabled)

    # ---------------------------------------------------------- trading
    @app.post("/api/trades/preview", dependencies=[Depends(write_guard)])
    def preview(body: TradeBody):
        req = TradeRequest(body.symbol.upper(), body.side, body.stop_loss, body.take_profit, body.risk_pct)
        return engine.preview(req, body.deviation_points)

    @app.post("/api/trades/execute", dependencies=[Depends(write_guard)])
    def execute(body: TradeBody, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        key = idem_key(idempotency_key)
        req = TradeRequest(body.symbol.upper(), body.side, body.stop_loss, body.take_profit, body.risk_pct)
        return engine.execute(req, key, body.deviation_points)

    @app.post("/api/trades/close", dependencies=[Depends(write_guard)])
    def close(body: CloseBody, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        key = idem_key(idempotency_key)
        return engine.close(body.ticket, body.volume, key, body.deviation_points)

    class StopBody(BaseModel):
        ticket: int
        stop: float

    @app.post("/api/trades/stop", dependencies=[Depends(write_guard)])
    def move_stop(body: StopBody, idempotency_key: str | None = Header(default=None, alias="Idempotency-Key")):
        key = idem_key(idempotency_key)
        return engine.move_stop(body.ticket, body.stop, key)

    @app.post("/api/test-trade", dependencies=[Depends(write_guard)])
    def test_trade():
        return engine.test_trade()

    @app.post("/api/test-trade/close", dependencies=[Depends(write_guard)])
    def test_trade_close():
        return engine.close_all_trades()

    @app.post("/api/trades/close-all", dependencies=[Depends(write_guard)])
    def close_all():
        return engine.close_all_trades()

    @app.post("/api/emergency-stop", dependencies=[Depends(write_guard)])
    def emergency(body: EmergencyRequest):
        return mapped(engine.emergency_stop, body.active, body.reason, body.confirmation)

    # ---------------------------------------------------------- websocket
    @app.websocket("/ws")
    async def ws(socket: WebSocket):
        await socket.accept()
        try:
            first = await asyncio.wait_for(socket.receive_json(), timeout=10)
        except (asyncio.TimeoutError, WebSocketDisconnect, ValueError):
            await socket.close(code=4401)
            return
        token = first.get("token", "") if isinstance(first, dict) else ""
        if not hmac.compare_digest(str(token), settings.api_token):
            await socket.send_json({"type": "error", "detail": "unauthorised"})
            await socket.close(code=4401)
            return
        await socket.send_json({"type": "hello", "service": "gold-sniperz"})
        last_seq = 0
        last_status = 0.0
        try:
            while True:
                now = time.monotonic()
                if now - last_status >= 2.0:
                    await socket.send_json({"type": "status", "data": engine.status()})
                    last_status = now
                for event in engine.events_since(last_seq):
                    last_seq = event["seq"]
                    await socket.send_json({"type": "event", "data": event})
                await asyncio.sleep(0.5)
        except (WebSocketDisconnect, RuntimeError):
            return

    # ---------------------------------------------------------- background verifier
    if start_background:
        def loop():
            while True:
                try:
                    engine.tick()
                except Exception:  # keep the verifier alive
                    log.exception("connection tick failed")
                try:
                    news.poll_due()
                except Exception:
                    log.exception("news poll failed")
                try:
                    engine.scanner_tick()
                except Exception:
                    log.exception("scanner tick failed")
                time.sleep(1)

        threading.Thread(target=loop, name="mt5-heartbeat", daemon=True).start()

    @app.get("/api/news/status", dependencies=[Depends(auth)])
    def news_status():
        return {"sources": news.public_status(), "items_cached": len(news.items)}

    @app.post("/api/news/poll", dependencies=[Depends(write_guard)])
    def news_poll():
        return {"results": news.poll_due()}

    @app.get("/api/news/blocked/{symbol}", dependencies=[Depends(auth)])
    def news_blocked(symbol: str):
        if not re.fullmatch(SYMBOL_PATTERN[1:-1], symbol):
            raise HTTPException(status_code=422, detail="Invalid symbol")
        hit = news.blocked(symbol.upper())
        return {"blocked": hit is not None,
                "event": None if hit is None else {"title": hit.title, "currency": hit.currency,
                                                   "time": hit.time, "source": hit.source}}

    mount_relay(app, relay_store, owner_auth=auth)
    return app


def get_app() -> FastAPI:
    """Entry point for `uvicorn goldsniperz.app:get_app --factory`."""
    return create_app()
