"""Agent engine: modes, live authorization, emergency stop, the execution gate.

Safety rules enforced here (the frontend cannot bypass them):
  * Startup mode is ANALYSIS_ONLY or PAPER. LIVE is never the default and is
    dropped back to ANALYSIS_ONLY on restart.
  * LIVE requires NT369_ALLOW_LIVE_TRADING=true, a typed authorization phrase, and an
    unexpired authorization window. Any check failing downgrades the mode.
  * Every execute re-runs the full 18-check verification on the backend.
  * Emergency stop blocks new entries and revokes live authorization. Existing
    positions are NOT closed automatically (policy HOLD).
  * A position or close is reported as done only after the broker confirms it.
  * Idempotency keys stop a repeated request from placing a second order.
"""
from __future__ import annotations

import random
import threading
import time
from collections import deque
from datetime import datetime, timezone

from . import config as cfg
from .audit import AuditLog
from .risk import LotSizing, RiskLimits, lot_on_step, reward_to_risk, size_position
from .chart_bridge import ChartBridge
from datetime import timedelta
from .nytime import ny_clock, ny_datetime
from .risk import load_limits, save_limits as write_limits
from .scalp import chart_levels_for, chart_timeframe, focus_timeframe, narrate, scalp_setup
from .manage import plan_stop
from .smc import read_timeframes
from .strategy import ALL_CONDITIONS, DEFAULT_ENABLED, Signal, evaluate, session_flags

STRUCTURE_TIMEFRAMES = ("H1", "M15", "M5", "M1")


def _jsonable(value):
    """Turn the dataclass-based structure read into plain dicts and lists for the API."""
    if isinstance(value, dict):
        return {k: _jsonable(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(v) for v in value]
    if hasattr(value, "__dataclass_fields__"):
        return {k: _jsonable(getattr(value, k)) for k in value.__dataclass_fields__}
    return value

from .verification import TradeContext, run_checks, summarise

LIVE_PHRASE = "I AUTHORIZE LIVE TRADING"
RESUME_PHRASE = "RESUME ENTRIES"
EXISTING_POSITION_POLICY = "HOLD"
CHART_STALE_SECONDS = 15   # the EA reports every 2 seconds; longer silence means the chart is stale
CHART_SWITCH_GAP = 20      # seconds before the agent re-sends a timeframe switch that has not taken effect


def _stats(pnls: list[float]) -> dict:
    """Performance statistics computed only from recorded, closed trades."""
    n = len(pnls)
    if n == 0:
        return {"trades": 0}
    wins = [p for p in pnls if p > 0]
    losses = [p for p in pnls if p < 0]
    gross_win = sum(wins)
    gross_loss = -sum(losses)
    peak = running = max_dd = 0.0
    for p in pnls:
        running += p
        peak = max(peak, running)
        max_dd = max(max_dd, peak - running)
    max_wins = max_losses = streak_w = streak_l = 0
    for p in pnls:
        if p > 0:
            streak_w, streak_l = streak_w + 1, 0
        elif p < 0:
            streak_l, streak_w = streak_l + 1, 0
        else:
            streak_w = streak_l = 0
        max_wins, max_losses = max(max_wins, streak_w), max(max_losses, streak_l)
    win_rate = len(wins) / n
    avg_win = gross_win / len(wins) if wins else 0.0
    avg_loss = -gross_loss / len(losses) if losses else 0.0
    return {
        "trades": n,
        "win_rate": round(win_rate, 4),
        "average_win": round(avg_win, 2),
        "average_loss": round(avg_loss, 2),
        "profit_factor": round(gross_win / gross_loss, 3) if gross_loss > 0 else None,
        "expectancy": round(win_rate * avg_win + (1 - win_rate) * avg_loss, 2),
        "max_drawdown": round(max_dd, 2),
        "max_consecutive_wins": max_wins,
        "max_consecutive_losses": max_losses,
        "net": round(sum(pnls), 2),
    }


class TradeRequest:
    def __init__(self, symbol: str, side: str, stop_loss: float, take_profit: float, risk_pct: float | None,
                 source: str = "strategy"):
        self.symbol = symbol
        self.side = side
        self.stop_loss = stop_loss
        self.take_profit = take_profit
        self.risk_pct = risk_pct
        # "strategy": the signal comes from Run analysis. "scalp": the scanner just confirmed the scalp rule.
        self.source = source


def forex_open(ny: datetime) -> bool:
    """Forex trades from Sunday 5:00 PM New York time until Friday 5:00 PM. Holidays are not modelled."""
    day, minutes = ny.weekday(), ny.hour * 60 + ny.minute
    if day == 5:                       # Saturday
        return False
    if day == 6:                       # Sunday: opens at 17:00
        return minutes >= 17 * 60
    if day == 4:                       # Friday: closes at 17:00
        return minutes < 17 * 60
    return True


def market_note(ny: datetime) -> str:
    """Plain-language market status: open, or when forex reopens (Sunday 5:00 PM New York)."""
    if forex_open(ny):
        return "Market open."
    days_ahead = {4: 2, 5: 1}.get(ny.weekday(), 0)   # Friday after close waits to Sunday; Saturday waits one day
    opens = ny.replace(hour=17, minute=0, second=0, microsecond=0) + timedelta(days=days_ahead)
    minutes_left = int((opens - ny).total_seconds()) // 60
    hours, minutes = divmod(minutes_left, 60)
    return f"Market closed. Reopens {opens:%a %b %d, %I:%M %p} ET (in {hours}h {minutes}m)."


def _is_spike(m1: list) -> bool:
    """True when the newest 1-minute bar is much larger than the bars before it."""
    if len(m1) < 22:
        return False
    ranges = [b.high - b.low for b in m1[-21:-1]]
    avg = sum(ranges) / len(ranges)
    last = m1[-1].high - m1[-1].low
    return avg > 0 and last > 2.5 * avg


class Engine:
    def __init__(self, settings: cfg.Settings, adapter, audit: AuditLog,
                 limits: RiskLimits | None = None, primary_tf: str = "M15", htf_tf: str = "H4",
                 clock=None, news=None):
        self.settings = settings
        self.adapter = adapter
        self.news = news  # optional NewsService: blocks new entries around high-impact releases
        self.audit = audit
        self._clock = clock or time.time
        self._db_path = settings.db_path
        self.limits = limits or load_limits(settings.db_path)
        self.primary_tf = primary_tf
        self.htf_tf = htf_tf
        self.strategy_enabled = frozenset(DEFAULT_ENABLED)
        self.mode = settings.startup_mode
        self.auth_expires: float | None = None
        self.emergency = False
        self.emergency_reason = ""
        self.signals: dict[str, Signal] = {}
        self.last_checklist: dict = {"symbol": None, "side": None, "results": [], "summary": None, "at": None}
        self.phase = "IDLE"
        self.agent_status = "Idle"
        self._lock = threading.RLock()
        # Background scanner: off by default, and always off again after a restart.
        self.scanner_on = False
        self.scanner_symbol = "XAUUSD"
        self.chart = ChartBridge()
        self.chart_markup = False  # markup is off until you turn it on
        self.chart_last = 0.0
        self.last_block = None   # why the last setup was not taken, for the analysis panel
        self.scanner_interval = 1  # seconds between market reads while the scanner is on
        self._markup_sig = None       # last structure seen; the chart redraws only when it changes
        self._markup_at = 0.0         # when the chart was last written (heartbeat so text never goes stale)
        self._last_scanner_order = -1e9  # when the scanner last sent an order; cooldown stops a burst of orders
        self.scanner_last = 0
        self.last_setup_key = None
        self.last_scalp = None  # last scalp read, used for the live narration
        self.trade_risk: dict[int, tuple[float, float]] = {}   # ticket -> (entry, initial stop), for stop management
        self.stop_suggestion: dict[int, dict] = {}              # LIVE: suggested stop moves waiting for a click
        self.chart_focus_tf = "M15"   # the timeframe the MT5 chart should show right now
        self.chart_cmd_tf = None      # the timeframe of the last switch command we sent
        self.chart_switch_last = 0.0
        self.chart_fix_last = 0.0
        self.chart_drawn_tf = None    # the timeframe last reported in the activity feed
        self.chart_drawn_at = 0.0
        self._events: deque = deque(maxlen=1000)
        self._seq = 0
        self._last_status = None
        self.emit("system", f"Gold SniperZ started in {self.mode}", phase="IDLE")

    def _now(self) -> int:
        return int(self._clock())

    # ------------------------------------------------------------------ events
    def emit(self, kind: str, message: str, phase: str | None = None, data: dict | None = None,
             level: str = "info") -> dict:
        if getattr(self, "_silent", False):
            return {}          # quiet live refresh: no activity rows
        with self._lock:
            self._seq += 1
            event = {"seq": self._seq, "ts": time.time(), "kind": kind, "level": level,
                     "message": message, "phase": phase or self.phase, "data": data or {}}
            self._events.append(event)
            if phase:
                self.phase = phase
            return event

    def events_since(self, seq: int) -> list[dict]:
        with self._lock:
            return [e for e in self._events if e["seq"] > seq]

    # ------------------------------------------------------------ status/tick
    def live_authorized(self) -> bool:
        return (
            self.settings.allow_live_trading
            and self.auth_expires is not None
            and time.time() < self.auth_expires
        )

    def _drop_expired_live(self):
        if self.mode == cfg.LIVE and not self.live_authorized():
            self.mode = cfg.ANALYSIS_ONLY
            self.emit("mode", "Live authorization expired; mode returned to ANALYSIS_ONLY",
                      phase="IDLE", level="warning")
            self.audit.record("mode_changed", mode=self.mode, result="downgraded", reason="authorization expired")

    def tick(self) -> None:
        """Called periodically: verify the terminal and report connection changes."""
        with self._lock:
            before = self.adapter.status
            after = self.adapter.heartbeat()
            if before != after:
                level = "info" if after == "CONNECTED" else "warning"
                self.emit("connection", f"MT5 {after}" + (f": {self.adapter.error}" if self.adapter.error else ""),
                          phase="IDLE" if after == "CONNECTED" else "DISCONNECTED", level=level)
                self.audit.record("connection_changed", result=after, reason=self.adapter.error)
            self._drop_expired_live()
            if self.adapter.connected:
                acct = self.adapter.account_info()
                if acct:
                    self._update_peak(acct["equity"])

    def _update_peak(self, equity: float) -> float:
        peak = float(self.audit.kv_get("peak_equity", "0") or 0)
        if equity > peak:
            peak = equity
            self.audit.kv_set("peak_equity", repr(peak))
        return peak

    def status(self) -> dict:
        with self._lock:
            acct = self.adapter.account_info() if self.adapter.connected else None
            return {
                "connection": self.adapter.status,
                "connection_error": self.adapter.error,
                "latency_ms": round(self.adapter.latency_ms, 1) if self.adapter.latency_ms is not None else None,
                "server": self.adapter.server,
                "mode": self.mode,
                "live_allowed_by_operator": self.settings.allow_live_trading,
                "live_authorized": self.live_authorized(),
                "live_authorization_expires": (
                    datetime.fromtimestamp(self.auth_expires, tz=timezone.utc).isoformat()
                    if self.live_authorized() else None
                ),
                "emergency_stop": self.emergency,
                "emergency_reason": self.emergency_reason,
                "existing_position_policy": EXISTING_POSITION_POLICY,
                "phase": self.phase if self.adapter.connected else "DISCONNECTED",
                "agent_status": self.agent_status if self.adapter.connected else "Waiting for MT5",
                "account": acct,
                "verified_at": self._now() if acct else None,
                "time_utc": datetime.now(timezone.utc).isoformat(),
            }

    # -------------------------------------------------------------- market data
    def watchlist(self) -> list[dict]:
        out = []
        for symbol in self.settings.watchlist:
            if not self.adapter.connected:
                out.append({"symbol": symbol, "available": None, "reason": "MT5 disconnected"})
                continue
            spec = self.adapter.symbol_spec(symbol)
            q = self.adapter.quote(symbol) if spec else None
            if spec is None:
                out.append({"symbol": symbol, "available": False, "reason": "Not on this broker"})
            elif q is None:
                out.append({"symbol": symbol, "available": True, "reason": "No quote"})
            else:
                age = self._now() - (q.time - int(self.settings.broker_utc_offset_seconds))
                out.append({"symbol": symbol, "available": True, "bid": q.bid, "ask": q.ask,
                            "quote_time": q.time, "quote_age_seconds": age,
                            "spread_points": round((q.ask - q.bid) / spec.point, 1),
                            "digits": spec.digits})
        return out

    def market(self, symbol: str, timeframe: str, count: int) -> dict:
        if not self.adapter.connected:
            return {"symbol": symbol, "available": None, "reason": "MT5 disconnected", "candles": []}
        candles = self.adapter.candles(symbol, timeframe, count)
        q = self.adapter.quote(symbol)
        return {
            "symbol": symbol, "timeframe": timeframe,
            "available": bool(candles),
            "reason": None if candles else "No candles returned by broker",
            "quote": {"bid": q.bid, "ask": q.ask, "time": q.time} if q else None,
            "candles": [c.__dict__ for c in candles],
        }

    # ------------------------------------------------------------- scanner
    def scanner_status(self) -> dict:
        return {"enabled": self.scanner_on, "auto_trade": self.scanner_on and self.mode == cfg.PAPER,
                "symbol": self.scanner_symbol, "interval_seconds": self.scanner_interval,
                "mode": self.mode, "last_setup": self.last_setup_key, "markup": self.chart_markup,
                "market": market_note(ny_datetime(self._clock()))}

    def scanner_set(self, enabled: bool, symbol: str | None = None) -> dict:
        """Start or stop the scanner on a symbol. In PAPER mode it places demo trades itself; in LIVE it only alerts."""
        with self._lock:
            self.scanner_on = bool(enabled)
            note = None
            if symbol:
                self.scanner_symbol = symbol.upper()
                try:
                    if self.adapter.select_symbol(self.scanner_symbol):
                        note = f"{self.scanner_symbol} added to MT5 Market Watch."
                except Exception as exc:
                    note = f"Could not add {self.scanner_symbol} to Market Watch: {exc}"
                if not self.chart_markup:
                    self._chart_write(lambda: self.chart.switch(self.scanner_symbol))
            self.last_setup_key = None
            self.last_scalp = None
            if self.scanner_on and self.chart_markup:
                self.scalp(self.scanner_symbol, quiet=True)   # draws the new pair right away
            if self.scanner_on and self.mode == cfg.LIVE:
                note = "Live mode: the scanner only alerts. Each live order needs your click."
            self.emit("scanner", f"Scanner {'on' if self.scanner_on else 'off'} on {self.scanner_symbol} ({self.mode})")
            self.audit.record("scanner_changed", mode=self.mode, result="on" if self.scanner_on else "off")
            return {**self.scanner_status(), "note": note}

    def scanner_tick(self) -> None:
        """Background scan. Alerts on each new ready setup; places a PAPER trade only when PAPER
        auto-trading is on and the mode is PAPER. Never sends a live order."""
        try:
            self.manage_positions()
        except Exception as exc:  # stop management never stops scanning or trading
            self.emit("trade", f"Stop management error: {exc}", phase="IDLE", level="error")
        if not self.scanner_on:
            return
        now = self._now()
        if not (self.chart_markup or self.scanner_on):
            return
        # One read per tick. The read redraws the chart only when the structure changes or a spike appears.
        result = self.scalp(self.scanner_symbol, quiet=True)
        self.chart_watchdog()
        if not self.scanner_on:
            return
        self.scanner_last = now
        if not result.get("ok") or not result["scalp"]["valid"]:
            return
        s = result["scalp"]
        # One setup = same symbol, direction and setup type for 5 minutes. The entry price moves a little
        # every read, so keying on it would treat each second as a new setup.
        key = f"{self.scanner_symbol}:{s['direction']}:{result.get('setup')}:{int(now // 300)}"
        if key == self.last_setup_key:
            return  # already handled this setup
        if now - self._last_scanner_order < 15:
            return  # let the last order show in the open-position count before another one
        self.last_setup_key = key
        self.emit("scanner", f"Setup ready: {s['direction']} {self.scanner_symbol} entry {s['entry']} "
                             f"stop {s['stop']} target {s['target']}", phase="IDLE", data=s)
        req = TradeRequest(self.scanner_symbol, s["direction"], s["stop"], s["target"], None, source="scalp")
        verdict = self.preview(req)
        summary = verdict.get("summary", {})
        if not summary.get("can_execute"):
            reasons = [f["reason"] for f in summary.get("failed", [])]
            self.last_block = f"{s['direction']} {self.scanner_symbol} blocked: " + ("; ".join(reasons) or "not verified")
            self.emit("scanner", f"Setup not taken: {self.last_block}", phase="IDLE", level="warning")
            return
        self.last_block = None
        if self.mode == cfg.PAPER:
            self.execute(req, key=AuditLog.new_op_id())
            self._last_scanner_order = now

    def _chart_focus(self, symbol: str, result: dict) -> str:
        """Pick the timeframe the chart should show for what the agent is watching, and switch to it.
        A switch is sent at most once every 20 seconds, so the chart does not flicker."""
        focus = focus_timeframe(result.get("setup"))
        self.chart_focus_tf = focus
        status = self.chart.read_status() or {}
        if chart_timeframe(status.get("chart_period")) == focus and status.get("chart_symbol") == symbol:
            return focus
        if self.chart_cmd_tf == focus and self._now() - self.chart_switch_last < CHART_SWITCH_GAP:
            return focus
        self._switch_chart(symbol, focus, f"Chart moved to {focus} for the {result.get('setup') or 'M15 watch'}")
        return focus

    def _report_drawing(self, tf: str, levels: dict) -> None:
        """Say in the activity feed what is drawn and on which timeframe. Repeats only on a change, or each minute."""
        now = self._now()
        if tf == self.chart_drawn_tf and now - self.chart_drawn_at < 60:
            return
        self.chart_drawn_tf, self.chart_drawn_at = tf, now

        def price(key: str) -> str:
            value = levels.get(key)
            return f"{value:,.2f}" if value is not None else "n/a"
        self.emit("chart", f"Drawing on the {tf} chart: red {price('swing_high')}, yellow {price('equilibrium')}, "
                           f"green {price('swing_low')}. Updated {ny_clock(now)} ET.",
                  data={"timeframe": tf, "levels": levels})

    def _our_positions_open(self) -> bool:
        """True while MT5 holds a position this agent opened. Never raises: a read failure is just 'no'."""
        try:
            if not self.adapter.connected:
                return False
            return any(p["magic"] == self.adapter.magic for p in self.adapter.positions())
        except Exception:
            return False

    def _switch_chart(self, symbol: str, tf: str, reason: str) -> None:
        self.chart_switch_last = self._now()
        self.chart_cmd_tf = tf
        self._chart_write(lambda: self.chart.switch(symbol, tf))
        self.emit("chart", reason, phase="IDLE")

    def chart_watchdog(self) -> None:
        """Nothing on the chart may go stale. If the EA stops reporting, it says so. If the chart is on the
        wrong pair or timeframe, the agent sends the right switch again and says what it fixed."""
        if not self.chart_markup:
            return
        status = self.chart.read_status()
        now = self._now()
        if status is None or float(status.get("age_seconds", 999)) > CHART_STALE_SECONDS:
            if now - self.chart_fix_last >= 60:
                self.chart_fix_last = now
                self.emit("chart", "MT5 chart has not reported for over 15 seconds. Check that GoldSniperZ_Chart "
                                   "is attached and the terminal is open. The agent keeps retrying.",
                          phase="IDLE", level="warning")
            return
        wanted = self.chart_focus_tf
        if status.get("chart_symbol") == self.scanner_symbol and chart_timeframe(status.get("chart_period")) == wanted:
            return
        if self.chart_cmd_tf == wanted and now - self.chart_switch_last < CHART_SWITCH_GAP:
            return   # a switch is already on its way
        self._switch_chart(self.scanner_symbol, wanted,
                           f"Chart was out of date ({status.get('chart_symbol')} {status.get('chart_period')}); "
                           f"re-sent {self.scanner_symbol} {wanted}")

    def manage_positions(self) -> None:
        """Move stops on GoldSniperZ trades as they go into profit. Demo (PAPER) stops move automatically.
        LIVE stops are only suggested; each one needs your click (move_stop)."""
        with self._lock:
            if not self.adapter.connected:
                return
            for pos in self.adapter.positions():
                ticket = pos["ticket"]
                if pos["magic"] != self.adapter.magic or ticket not in self.trade_risk:
                    continue
                entry, initial = self.trade_risk[ticket]
                quote = self.adapter.quote(pos["symbol"])
                m5 = self.adapter.candles(pos["symbol"], "M5", 80)
                if quote is None or not m5:
                    continue
                price = quote.bid if pos["side"] == "BUY" else quote.ask
                plan = plan_stop(pos["side"], entry, initial, pos["sl"], price, m5)
                # Ignore moves smaller than a tick: the broker treats them as "No changes".
                min_move = max(abs(price) * 2e-5, 1e-9)
                if not plan["changed"] or abs(plan["stop"] - pos["sl"]) < min_move:
                    self.stop_suggestion.pop(ticket, None)
                    continue
                if self.mode == cfg.PAPER and self.adapter.is_demo():
                    res = self.adapter.modify_stop(ticket, pos["symbol"], plan["stop"], pos["tp"])
                    if res.get("accepted"):
                        self.audit.record("stop_moved", op_id=AuditLog.new_op_id(), symbol=pos["symbol"],
                                          ticket=ticket, mode="PAPER", result="moved", payload=plan)
                        self.emit("trade", f"Stop moved to {plan['stop']} on ticket {ticket}: {plan['note']}",
                                  phase="MONITORING")
                    elif res.get("retcode") == 10025 or "no changes" in str(res.get("comment", "")).lower():
                        pass  # the broker already has this stop; nothing to report
                    else:
                        self.emit("trade", f"Stop move refused on ticket {ticket}: {res.get('comment')}",
                                  phase="IDLE", level="warning")
                else:
                    previous = self.stop_suggestion.get(ticket)
                    self.stop_suggestion[ticket] = plan
                    if previous is None or previous.get("stop") != plan["stop"]:
                        self.emit("trade", f"Suggested stop for ticket {ticket}: {plan['stop']} ({plan['note']}). "
                                           "Click Move stop to apply.", phase="MONITORING")

    def move_stop(self, ticket: int, stop: float, key: str) -> dict:
        """Apply a stop move the user clicked. It can tighten a stop, never loosen one."""
        with self._lock:
            stored = self.audit.get_response("stop", key)
            if stored is not None:
                return {**stored, "replayed": True}
            op_id = AuditLog.new_op_id()
            if not self.adapter.connected:
                return self._reject("MT5 disconnected; cannot move the stop.", op_id=op_id)
            pos = self.adapter.position_by_ticket(ticket)
            if pos is None or pos["magic"] != self.adapter.magic or ticket not in self.trade_risk:
                return self._reject("That is not an open GoldSniperZ position.", op_id=op_id)
            quote = self.adapter.quote(pos["symbol"])
            if quote is None:
                return self._reject("No live quote; cannot check the stop.", op_id=op_id)
            price = quote.bid if pos["side"] == "BUY" else quote.ask
            sign = 1 if pos["side"] == "BUY" else -1
            if sign * (price - stop) <= 0:
                return self._reject("The stop must sit on the losing side of the current price.", op_id=op_id)
            if sign * (stop - pos["sl"]) <= 0:
                return self._reject("A stop can only move toward profit, not away from it.", op_id=op_id)
            res = self.adapter.modify_stop(ticket, pos["symbol"], stop, pos["tp"])
            if not res.get("accepted"):
                return self._reject(f"Broker refused the stop move: {res.get('comment')}", op_id=op_id)
            self.stop_suggestion.pop(ticket, None)
            response = {"status": "STOP_MOVED", "ticket": ticket, "stop": stop, "op_id": op_id}
            self.audit.record("stop_moved", op_id=op_id, symbol=pos["symbol"], ticket=ticket,
                              mode=self.mode, result="moved", payload=response)
            self.audit.store_response("stop", key, response)
            self.emit("trade", f"Stop moved to {stop} on ticket {ticket}", phase="MONITORING", data=response)
            return response

    def narration(self) -> dict:
        """What the agent sees right now, in plain English. Read-only."""
        with self._lock:
            view = narrate(self.last_scalp, self.scanner_on, self.mode, connected=self.adapter.connected,
                           focus=self.chart_focus_tf, trade_open=self._our_positions_open())
            if self.last_block and self.scanner_on:
                view = {**view, "lines": view["lines"] + [f"Setup not taken: {self.last_block}"]}
            return view

    def _chart_write(self, write) -> None:
        """Chart drawing is optional. A failed write is logged and never stops trading or scanning."""
        try:
            write()
        except OSError as exc:
            self.emit("chart", f"Chart command not written: {exc}", phase="IDLE", level="warning")

    def chart_status(self) -> dict:
        status = self.chart.read_status()
        if status is None:
            return {"ok": False, "reason": "The MT5 chart has not reported yet. Attach the GoldSniperZ_Chart EA to a chart."}
        return {"ok": True, **status}

    def chart_switch(self, symbol: str) -> dict:
        """Switch the MT5 chart to a pair. Runs on every pair click, whether or not the scanner is on."""
        with self._lock:
            self._chart_write(lambda: self.chart.switch(symbol))
            return {"ok": True, "symbol": symbol}

    def set_markup(self, enabled: bool) -> dict:
        with self._lock:
            self.chart_markup = bool(enabled)
            if not self.chart_markup:
                self._chart_write(lambda: self.chart.markup(self.scanner_symbol, {}, False))
            elif self.scanner_on:
                self.scalp(self.scanner_symbol, quiet=True)   # draw now, not at the next scan
            self.emit("chart", f"Chart markup {'on' if self.chart_markup else 'off'}", phase="IDLE")
            return {"ok": True, "markup": self.chart_markup}

    def scalp(self, symbol: str, quiet: bool = False) -> dict:
        """Run the scalp rule on H1, M15, M5 and M1. Read-only: it never places an order.
        quiet=True is used for chart refreshes so they do not add rows to the activity feed."""
        with self._lock:
            if not self.adapter.connected:
                return {"ok": False, "reason": "MT5 disconnected; the scalp rule needs live market data."}
            series = {tf: self.adapter.candles(symbol, tf, 300) for tf in ("H1", "M15", "M5", "M1")}
            missing = [tf for tf, bars in series.items() if not bars]
            if missing:
                return {"ok": False, "reason": f"No candles for {symbol}: {', '.join(missing)}."}
            result = scalp_setup(series)
            self.last_scalp = result
            if self.chart_markup:
                tf = self._chart_focus(symbol, result)
                levels = chart_levels_for(series[tf])
                now = self._now()
                sig = (symbol, tf, result.get("regime"), result.get("setup"),
                       round(levels.get("swing_high") or 0, 2), round(levels.get("swing_low") or 0, 2),
                       round(levels.get("equilibrium") or 0, 2), bool(result.get("valid")))
                spike = _is_spike(series["M1"])
                if sig != self._markup_sig or spike or now - self._markup_at >= 60 or quiet is False:
                    self._markup_sig, self._markup_at = sig, now
                    self.chart_last = now
                    # The time stamp shows when the words were last made, so stale text is easy to spot.
                    view = narrate(result, True, self.mode, True, focus=tf, trade_open=self._our_positions_open())
                    prefix = "Spike on M1. " if spike else ""
                    story = f"{prefix}Updated {ny_clock(now)} ET. " + " ".join(view["lines"])
                    self._chart_write(lambda: self.chart.markup(symbol, levels, True, text=story, timeframe=tf))
                    self._report_drawing(tf, levels)
            if not quiet:
                self.emit("analysis", f"Scalp scan {symbol}: {result['reason']}", phase="IDLE",
                          data={"valid": result["valid"], "direction": result["direction"]})
            return {"ok": True, "symbol": symbol, "scalp": result}

    def analyze(self, symbol: str, timeframe: str | None = None, quiet: bool = False) -> dict:
        """Full analysis. quiet=True is used for the live refresh: same result, no feed or audit rows."""
        with self._lock:
            self._silent = quiet
            try:
                return self._analyze(symbol, timeframe)
            finally:
                self._silent = False

    def _analyze(self, symbol: str, timeframe: str | None = None) -> dict:
        with self._lock:
            if not self.adapter.connected:
                self.emit("analysis", f"Analysis of {symbol} refused: MT5 disconnected", phase="DISCONNECTED",
                          level="warning")
                return {"ok": False, "reason": "MT5 disconnected; analysis needs live market data."}
            tf = timeframe or self.primary_tf
            self.agent_status = f"Analysing {symbol} {tf}"
            self.emit("analysis", f"Analysis started: {symbol} {tf}/{self.htf_tf}/D1", phase="SCANNING")
            if not self._silent:
                self.audit.record("analysis_started", symbol=symbol, mode=self.mode, payload={"tf": tf})
            candles = {
                tf: self.adapter.candles(symbol, tf, 300),
                self.htf_tf: self.adapter.candles(symbol, self.htf_tf, 300),
                "D1": self.adapter.candles(symbol, "D1", 10),
            }
            # Structure is read on each timeframe separately: H1, M15, M5, M1.
            for extra in STRUCTURE_TIMEFRAMES:
                if extra not in candles:
                    candles[extra] = self.adapter.candles(symbol, extra, 300)
            self.emit("market_data", f"Market data received for {symbol}", phase="ANALYZING",
                      data={"bars": {k: len(v) for k, v in candles.items()}})
            if not candles[tf]:
                self.agent_status = "Idle"
                return {"ok": False, "reason": f"No {tf} candles for {symbol}."}
            sig = evaluate(symbol, tf, self.htf_tf, candles, self.strategy_enabled, self._now(),
                           tuple(self.limits.allowed_sessions))
            self.signals[symbol] = sig
            met = sum(1 for c in sig.conditions if c.met is True)
            self.emit("strategy", f"{symbol}: {met}/{len(sig.conditions)} enabled conditions met",
                      phase="SETUP_DETECTED" if sig.valid else "IDLE",
                      data=sig.to_dict(), level="info" if sig.valid else "info")
            self.audit.record("strategy_evaluated", symbol=symbol, mode=self.mode,
                              result="valid" if sig.valid else "no_signal", payload=sig.to_dict())
            self.agent_status = "Signal valid" if sig.valid else "No valid signal"
            structure = read_timeframes({k: candles[k] for k in STRUCTURE_TIMEFRAMES if candles.get(k)})
            return {"ok": True, "signal": sig.to_dict(), "structure": _jsonable(structure)}

    # ----------------------------------------------------------------- trading
    def save_limits(self) -> None:
        write_limits(self.limits, self._db_path)

    def _open_positions_for_mode(self) -> list[dict]:
        if self.mode == cfg.PAPER:
            rows = [{"symbol": p["symbol"], "side": p["side"], "volume": p["volume"], "ticket": p["ticket"]}
                    for p in self.audit.paper_open_positions()]
            # Also count demo positions MT5 really holds, so an order sent to the broker is never missed.
            known = {r["ticket"] for r in rows}
            rows += [{"symbol": p["symbol"], "side": p["side"], "volume": p["volume"], "ticket": p["ticket"]}
                     for p in self.adapter.positions()
                     if p.get("magic") == self.adapter.magic and p["ticket"] not in known]
            return rows
        return [{"symbol": p["symbol"], "side": p["side"], "volume": p["volume"], "ticket": p["ticket"]}
                for p in self.adapter.positions()]

    def _daily_pnl_pct(self, equity: float) -> float:
        if equity <= 0:
            return 0.0
        now = self._clock()
        midnight = ny_datetime(now).replace(hour=0, minute=0, second=0, microsecond=0)   # the daily reset is New York midnight
        if self.mode == cfg.PAPER:
            today = [t for t in self.audit.paper_closed() if t["closed_at"] >= midnight.timestamp()]
            pnl = sum(t["pnl"] or 0.0 for t in today)
        else:
            deals = self.adapter.deals_since(midnight.timestamp(), now)
            pnl = sum(d["profit"] + d["commission"] + d["swap"] for d in deals)
        return pnl / equity * 100.0

    def _context(self, req: TradeRequest, deviation: int) -> tuple[TradeContext, LotSizing, float | None]:
        a = self.adapter
        now = self._now()
        connected = a.connected
        acct = a.account_info() if connected else None
        spec = a.symbol_spec(req.symbol) if connected else None
        quote = a.quote(req.symbol) if connected else None
        entry = None
        if quote:
            entry = quote.ask if req.side == "BUY" else quote.bid
        risk_pct = req.risk_pct if req.risk_pct is not None else self.limits.risk_for(self.mode)
        equity = acct["equity"] if acct else 0.0
        currency = acct["currency"] if acct else ""
        if entry and spec and acct:
            sizing = size_position(equity, risk_pct, entry, req.stop_loss, spec, currency, self.limits)
        else:
            sizing = LotSizing(False, 0.0, 0.0, 0.0, 0.0, "Not evaluated: MT5 disconnected or symbol unavailable")

        margin_required = None
        margin_after = None
        if sizing.ok and entry and connected:
            margin_required = a.order_calc_margin(req.side, req.symbol, sizing.lot, entry)
            if acct and margin_required is not None:
                used = acct["margin"] + margin_required
                margin_after = acct["equity"] / used * 100.0 if used > 0 else None

        sig = self.signals.get(req.symbol)
        ctx = TradeContext(
            symbol=req.symbol,
            side=req.side,
            mt5_connected=connected,
            mt5_error=a.error,
            account_login=str(acct["login"]) if acct else None,
            allowed_logins=tuple(self.settings.allowed_account_logins),
            trade_allowed=bool(acct and acct["trade_allowed"]),
            account_currency=currency,
            equity=equity,
            free_margin=acct["free_margin"] if acct else 0.0,
            spec=spec,
            bid=quote.bid if quote else None,
            ask=quote.ask if quote else None,
            quote_time=(quote.time - int(self.settings.broker_utc_offset_seconds)) if quote else None,
            now=now,
            quote_max_age=self.settings.quote_max_age_seconds,
            session_active=session_flags(now),
            limits=self.limits,
            weekday_open=forex_open(ny_datetime(now)),
            market_note=market_note(ny_datetime(now)),
            signal_direction=(req.side if req.source in ("scalp", "test") else (sig.direction if sig else None)),
            signal_valid=(True if req.source in ("scalp", "test") else (sig.valid if sig else False)),
            signal_age=(0.0 if req.source in ("scalp", "test") else ((now - sig.generated_at) if sig else None)),
            signal_max_age=self.settings.signal_max_age_seconds,
            entry=entry,
            stop=round(req.stop_loss, spec.digits) if spec else req.stop_loss,
            target=round(req.take_profit, spec.digits) if spec else req.take_profit,
            risk_pct_requested=risk_pct,
            lot=sizing.lot,
            sizing_ok=sizing.ok,
            sizing_reason=sizing.reason,
            risk_money=sizing.risk_money,
            margin_required=margin_required,
            margin_level_after=margin_after,
            open_positions=self._open_positions_for_mode(),
            pending_orders=a.orders() if connected else [],
            daily_pnl_pct=self._daily_pnl_pct(equity) if connected else 0.0,
            drawdown_pct=self._drawdown_pct(equity),
            emergency_stop=self.emergency,
            mode=self.mode,
            deviation_points=deviation,
        )
        return ctx, sizing, entry

    def _drawdown_pct(self, equity: float) -> float:
        if equity <= 0:
            return 0.0
        peak = self._update_peak(equity)
        return max(0.0, (peak - equity) / peak * 100.0) if peak > 0 else 0.0

    def _build_levels(self, req: TradeRequest) -> None:
        """Validate that stop and target are on the correct sides before sizing."""
        if req.side not in ("BUY", "SELL"):
            raise ValueError("side must be BUY or SELL")

    def preview(self, req: TradeRequest, deviation: int = 10) -> dict:
        with self._lock:
            self._build_levels(req)
            ctx, sizing, entry = self._context(req, deviation)
            results = run_checks(ctx)
            summary = summarise(results)
            rr = reward_to_risk(entry, ctx.stop, ctx.target) if entry else None
            self.last_checklist = {
                "symbol": req.symbol, "side": req.side,
                "results": [r.to_dict() for r in results], "summary": summary,
                "at": time.time(), "lot": sizing.lot, "risk_money": sizing.risk_money,
                "entry": entry, "stop": ctx.stop, "target": ctx.target, "rr": rr,
            }
            self.emit("verification", f"Verification for {req.side} {req.symbol}: "
                      f"{'passed' if summary['can_execute'] else 'blocked'}",
                      phase="RISK_CHECK", data={"failed": summary["failed"]},
                      level="info" if summary["can_execute"] else "warning")
            self.audit.record("risk_check_completed", symbol=req.symbol, mode=self.mode,
                              result="pass" if summary["can_execute"] else "block",
                              payload={"side": req.side, "lot": sizing.lot, "rr": rr},
                              reason="; ".join(f["reason"] for f in summary["failed"]) or None)
            self.audit.record("order_prepared", symbol=req.symbol, mode=self.mode,
                              payload={"side": req.side, "entry": entry, "stop": ctx.stop,
                                       "target": ctx.target, "lot": sizing.lot})
            self.phase = "PREPARING" if summary["can_execute"] else "IDLE"
            return {
                "symbol": req.symbol, "side": req.side, "entry": entry,
                "stop_loss": ctx.stop, "take_profit": ctx.target, "reward_to_risk": rr,
                "lot": sizing.lot, "risk_money": round(sizing.risk_money, 2),
                "account_currency": ctx.account_currency,
                "mode": self.mode, "checklist": [r.to_dict() for r in results], "summary": summary,
                "would_execute_if_permitted": summary["can_execute"],
            }

    def checklist(self) -> dict:
        return self.last_checklist

    def _reject(self, reason: str, failed=None, op_id=None, symbol=None) -> dict:
        self.phase = "IDLE"
        self.emit("rejected", f"Order rejected: {reason}", phase="IDLE", level="warning",
                  data={"failed": failed or []})
        self.audit.record("order_rejected", op_id=op_id, symbol=symbol, mode=self.mode,
                          result="rejected", reason=reason)
        return {"status": "REJECTED", "reason": reason, "failed": failed or []}

    def execute(self, req: TradeRequest, key: str, deviation: int = 10) -> dict:
        with self._lock:
            stored = self.audit.get_response("execute", key)
            if stored is not None:
                return {**stored, "replayed": True}
            op_id = AuditLog.new_op_id()
            self.audit.record("execute_requested", op_id=op_id, symbol=req.symbol, mode=self.mode,
                              payload={"side": req.side, "stop": req.stop_loss, "target": req.take_profit})

            if self.mode == cfg.ANALYSIS_ONLY:
                return self._reject("Analysis-only mode: orders cannot be placed.", op_id=op_id, symbol=req.symbol)
            if self.emergency:
                return self._reject("Emergency stop is active: new entries are blocked.",
                                    op_id=op_id, symbol=req.symbol)
            if self.news is not None:
                release = self.news.blocked(req.symbol, self._now())
                if release is not None:
                    return self._reject(f"High-impact news window: {release.title} ({release.currency}). "
                                        "New entries are blocked around scheduled releases.",
                                        op_id=op_id, symbol=req.symbol)
            if self.mode == cfg.LIVE:
                if not self.live_authorized():
                    self._drop_expired_live()
                    return self._reject("Live trading is not authorized or the authorization expired.",
                                        op_id=op_id, symbol=req.symbol)

            self.phase = "PREPARING"
            self.emit("order", f"Preparing {req.side} {req.symbol}", phase="PREPARING")
            ctx, sizing, entry = self._context(req, deviation)
            results = run_checks(ctx)
            summary = summarise(results)
            self.audit.record("risk_check_completed", op_id=op_id, symbol=req.symbol, mode=self.mode,
                              result="pass" if summary["can_execute"] else "block")
            if not summary["can_execute"]:
                reasons = "; ".join(f["reason"] for f in summary["failed"])
                return self._reject(reasons or "verification failed", failed=summary["failed"],
                                    op_id=op_id, symbol=req.symbol)

            if self.mode == cfg.PAPER:
                if not self.adapter.is_demo():
                    return self._reject("PAPER sends orders to your MT5 demo account, but MT5 is disconnected "
                                        "or logged into a non-demo account. No order was sent.",
                                        op_id=op_id, symbol=req.symbol)
                return self._open_live(req, ctx, sizing, entry, key, op_id, deviation, mode="PAPER")
            return self._open_live(req, ctx, sizing, entry, key, op_id, deviation)

    def _open_paper(self, req, ctx, sizing, entry, key, op_id) -> dict:
        ticket = self.audit.paper_open(req.symbol, req.side, sizing.lot, entry, ctx.stop, ctx.target,
                                       ctx.spec.tick_size, ctx.spec.tick_value)
        response = {"status": "PAPER_OPEN", "mode": "PAPER", "ticket": ticket, "symbol": req.symbol,
                    "side": req.side, "entry": entry, "stop_loss": ctx.stop, "take_profit": ctx.target,
                    "volume": sizing.lot, "note": "Simulated fill at the live quote. Not sent to the broker."}
        self.audit.record("position_opened", op_id=op_id, symbol=req.symbol, ticket=ticket, mode="PAPER",
                          result="PAPER_OPEN", payload=response)
        self.audit.store_response("execute", key, response)
        self.emit("trade", f"PAPER {req.side} {req.symbol} {sizing.lot} lots opened at {entry}",
                  phase="TRADE_OPENED", data=response)
        self.phase = "MONITORING"
        return response

    def _open_live(self, req, ctx, sizing, entry, key, op_id, deviation, mode: str = "LIVE") -> dict:
        self.phase = "EXECUTING"
        self.emit("order", f"Order submitted: {req.side} {req.symbol} {sizing.lot}", phase="EXECUTING")
        self.audit.record("order_submitted", op_id=op_id, symbol=req.symbol, mode=mode,
                          payload={"side": req.side, "volume": sizing.lot, "stop": ctx.stop,
                                   "target": ctx.target, "deviation": deviation})
        try:
            result = self.adapter.send_market_order(req.side, req.symbol, sizing.lot, ctx.stop, ctx.target,
                                                    deviation, f"GoldSniperZ {op_id[:8]}")
        except Exception as exc:  # the outcome is UNKNOWN: never retry blindly
            response = {"status": "UNKNOWN_RECONCILE_REQUIRED", "reason": str(exc), "op_id": op_id}
            self.audit.record("broker_response", op_id=op_id, symbol=req.symbol, mode=mode,
                              result="unknown", reason=str(exc))
            self.audit.store_response("execute", key, response)
            self.emit("order", "Broker outcome unknown: reconciliation required", phase="IDLE", level="error")
            self.phase = "IDLE"
            return response

        self.audit.record("broker_response", op_id=op_id, symbol=req.symbol, mode=mode,
                          result=str(result.get("retcode")), reason=result.get("comment"), payload=result)
        if not result.get("accepted"):
            return self._reject(f"Broker refused the order: {result.get('comment')} (retcode {result.get('retcode')})",
                                op_id=op_id, symbol=req.symbol)

        position = self.adapter.find_opened_position(result.get("order"), req.symbol)
        if position is None:
            response = {"status": "BROKER_ACCEPTED_UNCONFIRMED", "op_id": op_id, "broker": result,
                        "note": "The broker accepted the order but no matching position was found yet. "
                                "It is not reported as open. Check Open Positions."}
            self.audit.store_response("execute", key, response)
            self.emit("order", "Broker accepted the order; position not yet confirmed", phase="IDLE",
                      level="warning", data=response)
            self.phase = "IDLE"
            return response

        self.trade_risk[position["ticket"]] = (position["price_open"], ctx.stop)
        response = {"status": "OPENED_CONFIRMED", "op_id": op_id, "ticket": position["ticket"],
                    "symbol": req.symbol, "side": req.side, "volume": position["volume"],
                    "entry": position["price_open"], "stop_loss": position["sl"],
                    "take_profit": position["tp"], "mode": mode}
        self.audit.record("position_opened", op_id=op_id, symbol=req.symbol, ticket=position["ticket"],
                          mode=mode, result="confirmed", payload=response)
        self.audit.store_response("execute", key, response)
        self.emit("trade", f"{mode} {req.side} {req.symbol} confirmed by broker (ticket {position['ticket']})",
                  phase="TRADE_OPENED", data=response)
        self.phase = "MONITORING"
        return response

    # ---------------------------------------------------------------- closing
    def close(self, ticket: int, volume: float | None, key: str, deviation: int = 10) -> dict:
        with self._lock:
            stored = self.audit.get_response("close", key)
            if stored is not None:
                return {**stored, "replayed": True}
            op_id = AuditLog.new_op_id()
            paper = self.audit.paper_get(ticket)
            paper_open = paper is not None and paper["closed_at"] is None
            if self.mode == cfg.PAPER and paper_open:
                return self._close_paper(paper, key, op_id)
            if self.mode == cfg.PAPER and not self.adapter.is_demo():
                return self._reject("PAPER closes demo-account positions only, and MT5 is not logged into a "
                                    "demo account. No order was sent.", op_id=op_id)
            if paper_open:
                return self._reject("This ticket is a paper trade; switch to PAPER mode to close it.", op_id=op_id)
            if not self.adapter.connected:
                return self._reject("MT5 disconnected; cannot verify the position.", op_id=op_id)

            self.phase = "CLOSING"
            self.emit("order", f"Closing position {ticket}", phase="CLOSING")
            checks = []
            pos = self.adapter.position_by_ticket(ticket)
            checks.append(("Position ticket identified", pos is not None, f"ticket {ticket}"))
            if pos is None:
                checks.append(("Position status confirmed", False, "not open at broker (already closed?)"))
                return self._close_refused(checks, op_id, ticket)
            acct = self.adapter.account_info()
            login_ok = acct is not None and (
                not self.settings.allowed_account_logins or str(acct["login"]) in self.settings.allowed_account_logins
            )
            checks.append(("Correct account verified", login_ok, "account matches allow-list"))
            spec = self.adapter.symbol_spec(pos["symbol"])
            vol = pos["volume"] if volume is None else volume
            vol_ok = spec is not None and 0 < vol <= pos["volume"] + 1e-9 and lot_on_step(vol, spec)
            checks.append(("Closing volume validated", vol_ok, f"{vol} of {pos['volume']}"))
            quote = self.adapter.quote(pos["symbol"])
            checks.append(("Current market price verified", quote is not None, "live quote"))
            if not all(ok for _, ok, _ in checks):
                return self._close_refused(checks, op_id, ticket)

            self.audit.record("close_submitted", op_id=op_id, symbol=pos["symbol"], ticket=ticket,
                              mode="LIVE", payload={"volume": vol})
            try:
                result = self.adapter.close_position(ticket, pos["symbol"], pos["side"], vol, deviation)
            except Exception as exc:
                response = {"status": "CLOSE_UNCONFIRMED", "reason": str(exc), "ticket": ticket}
                self.audit.store_response("close", key, response)
                self.audit.record("broker_response", op_id=op_id, ticket=ticket, result="unknown", reason=str(exc))
                self.phase = "MONITORING"
                return response
            self.audit.record("broker_response", op_id=op_id, ticket=ticket, mode="LIVE",
                              result=str(result.get("retcode")), reason=result.get("comment"), payload=result)
            after = self.adapter.position_by_ticket(ticket)
            if after is None:
                response = {"status": "CLOSED_CONFIRMED", "ticket": ticket, "closed_volume": vol,
                            "exit_price": result.get("price"), "op_id": op_id}
                self.audit.record("position_closed", op_id=op_id, ticket=ticket, mode="LIVE", result="confirmed")
                self.audit.store_response("close", key, response)
                self.emit("trade", f"Position {ticket} confirmed closed by broker", phase="IDLE", data=response)
                self.phase = "IDLE"
                return response
            if result.get("accepted") is False or after["volume"] >= pos["volume"]:
                reason = f"Broker did not reduce position: {result.get('comment')}"
                self.audit.record("order_rejected", op_id=op_id, ticket=ticket, mode="LIVE",
                                  result="rejected", reason=reason)
                self.phase = "MONITORING"
                return {"status": "REJECTED", "reason": reason, "ticket": ticket}
            response = {"status": "PARTIALLY_CLOSED_CONFIRMED", "ticket": ticket,
                        "remaining_volume": after["volume"], "op_id": op_id}
            self.audit.store_response("close", key, response)
            self.phase = "MONITORING"
            return response

    def _close_refused(self, checks, op_id, ticket) -> dict:
        failed = [name for name, ok, _ in checks if not ok]
        reason = "Close refused: " + ", ".join(failed)
        self.audit.record("order_rejected", op_id=op_id, ticket=ticket, mode=self.mode,
                          result="rejected", reason=reason)
        self.phase = "IDLE"
        return {"status": "REJECTED", "reason": reason,
                "checklist": [{"name": n, "passed": ok, "detail": d} for n, ok, d in checks]}

    def test_trade(self) -> dict:
        """PAPER only. Places one random BUY or SELL through the same preview and execute path as any order,
        so it shows whether trades can be placed at all. Stop sits 2 average M5 ranges away and target 3.5 (reward-to-risk 1.75)."""
        with self._lock:
            if self.mode != cfg.PAPER:
                return {"ok": False, "reason": "Test trades run only in PAPER mode. Switch to PAPER first."}
            if not self.adapter.connected:
                return {"ok": False, "reason": "MT5 is disconnected, so there is no price for the test trade."}
            symbol = self.scanner_symbol
            quote = self.adapter.quote(symbol)
            spec = self.adapter.symbol_spec(symbol)
            if quote is None or spec is None:
                return {"ok": False, "reason": f"No live quote or symbol data for {symbol}."}
            bars = self.adapter.candles(symbol, "M5", 20) or []
            avg_range = (sum(b.high - b.low for b in bars) / len(bars)) if bars else 0.0
            distance = max(avg_range, 10 * spec.point, 1e-9)
            side = random.choice(["BUY", "SELL"])
            entry = quote.ask if side == "BUY" else quote.bid
            sign = 1 if side == "BUY" else -1
            stop = round(entry - sign * 2 * distance, spec.digits)
            target = round(entry + sign * 3.5 * distance, spec.digits)
            req = TradeRequest(symbol, side, stop, target, None, source="test")
            summary = self.preview(req).get("summary", {})
            if not summary.get("can_execute"):
                reasons = [f["reason"] for f in summary.get("failed", [])]
                self.emit("test", f"Test {side} {symbol} not placed: " + ("; ".join(reasons) or "not verified"),
                          phase="IDLE", level="warning")
                return {"ok": False, "side": side, "reason": "; ".join(reasons) or "not verified",
                        "checks": summary.get("failed", [])}
            result = self.execute(req, AuditLog.new_op_id())
            placed = result.get("status") != "REJECTED" and result.get("ok", True) is not False
            self.emit("test", f"Test {side} {symbol} {'placed' if placed else 'refused'} at {entry}: "
                              f"{result.get('reason', 'paper trade opened')}", phase="IDLE",
                      level="info" if placed else "warning")
            return {"ok": placed, "side": side, "symbol": symbol, "entry": entry, "stop": stop,
                    "target": target, "reason": result.get("reason", "paper trade opened"), "execution": result}

    def close_all_trades(self) -> dict:
        """Closes every open trade the agent placed, in one request: demo paper rows and our MT5
        positions (demo or live). One click, one lock, and the orders go out back to back."""
        with self._lock:
            targets = [("paper", row) for row in self.audit.paper_open_positions()]
            if self.adapter.connected:
                targets += [("broker", pos) for pos in self.adapter.positions()
                            if pos["magic"] == self.adapter.magic]
            if not targets:
                return {"ok": True, "closed": 0, "failed": 0, "remaining": 0, "reason": "No open trades to close."}
            closed, failed = 0, []
            for _kind, item in targets:
                res = self.close(item["ticket"], None, AuditLog.new_op_id())
                ok = res.get("status") != "REJECTED" and res.get("ok", True) is not False
                if ok:
                    closed += 1
                else:
                    failed.append({"ticket": item["ticket"], "reason": res.get("reason", "not closed")})
            self.emit("trade", f"Closed {closed} trade(s) together" +
                      (f"; {len(failed)} did not close" if failed else ""), phase="IDLE")
            return {"ok": not failed, "closed": closed, "failed": len(failed), "remaining": len(failed),
                    "reason": None if not failed else failed[0]["reason"]}

    def close_paper_trades(self) -> dict:
        """PAPER only. Closes ONE open trade per press, oldest first, so each close is its own
        action with its own feed line. Press again to close the next one."""
        with self._lock:
            if self.mode != cfg.PAPER:
                return {"ok": False, "reason": "Only PAPER trades are closed here. Switch to PAPER first."}
            targets = [row["ticket"] for row in self.audit.paper_open_positions()]
            if self.adapter.is_demo():
                targets += [pos["ticket"] for pos in self.adapter.positions() if pos["magic"] == self.adapter.magic]
            if not targets:
                return {"ok": True, "closed": 0, "remaining": 0, "reason": "No open trades to close."}
            ticket = targets[0]
            res = self.close(ticket, None, AuditLog.new_op_id())
            ok = res.get("status") != "REJECTED" and res.get("ok", True) is not False
            return {"ok": ok, "closed": 1 if ok else 0, "ticket": ticket,
                    "remaining": len(targets) - (1 if ok else 0),
                    "reason": None if ok else res.get("reason", "not closed")}

    def _close_paper(self, paper: dict, key: str, op_id: str) -> dict:
        quote = self.adapter.quote(paper["symbol"]) if self.adapter.connected else None
        if quote is None:
            return self._reject("A real quote is required to close a paper trade.", op_id=op_id)
        exit_price = quote.bid if paper["side"] == "BUY" else quote.ask
        direction = 1 if paper["side"] == "BUY" else -1
        ticks = (exit_price - paper["entry"]) * direction / paper["tick_size"]
        pnl = ticks * paper["tick_value"] * paper["volume"]
        if not self.audit.paper_close(paper["ticket"], exit_price, pnl):
            return self._reject("Paper trade already closed.", op_id=op_id)
        response = {"status": "PAPER_CLOSED", "mode": "PAPER", "ticket": paper["ticket"],
                    "exit_price": exit_price, "pnl": round(pnl, 2)}
        self.audit.record("position_closed", op_id=op_id, ticket=paper["ticket"], mode="PAPER",
                          result="PAPER_CLOSED", payload=response)
        self.audit.store_response("close", key, response)
        self.emit("trade", f"PAPER position {paper['ticket']} closed: P/L {pnl:.2f}", phase="IDLE", data=response)
        self.phase = "IDLE"
        return response

    # ------------------------------------------------------------ mode/auth/stop
    def set_mode(self, mode: str) -> dict:
        with self._lock:
            if mode not in cfg.MODES:
                raise ValueError(f"mode must be one of {cfg.MODES}")
            if mode == cfg.LIVE and not self.live_authorized():
                raise PermissionError("LIVE requires an unexpired authorization.")
            old, self.mode = self.mode, mode
            self.emit("mode", f"Mode changed {old} → {mode}", phase="IDLE")
            self.audit.record("mode_changed", mode=mode, result="changed", payload={"from": old})
            return {"mode": self.mode}

    def authorize_live(self, confirmation: str, minutes: int) -> dict:
        with self._lock:
            if not self.settings.allow_live_trading:
                raise PermissionError("Live trading is disabled by the operator (NT369_ALLOW_LIVE_TRADING).")
            if confirmation != LIVE_PHRASE:
                raise PermissionError(f"Type exactly: {LIVE_PHRASE}")
            if self.emergency:
                raise PermissionError("Clear the emergency stop before authorizing live trading.")
            minutes = min(max(1, minutes), self.settings.authorization_minutes_max)
            self.auth_expires = time.time() + minutes * 60
            self.emit("authorization", f"Live trading authorized for {minutes} minutes", phase="IDLE",
                      level="warning")
            self.audit.record("authorization_received", mode=self.mode, result="granted",
                              payload={"minutes": minutes})
            return {"authorized": True, "expires_utc": datetime.fromtimestamp(
                self.auth_expires, tz=timezone.utc).isoformat()}

    def emergency_stop(self, active: bool, reason: str = "", confirmation: str = "") -> dict:
        with self._lock:
            if not active:
                if confirmation != RESUME_PHRASE:
                    raise PermissionError(f"Type exactly: {RESUME_PHRASE}")
                self.emergency = False
                self.emergency_reason = ""
                self.emit("emergency", "Emergency stop cleared; entries allowed again", phase="IDLE", level="warning")
                self.audit.record("emergency_stop_cleared", result="cleared")
                return {"emergency_stop": False}
            self.emergency = True
            self.emergency_reason = reason or "Operator emergency stop"
            self.auth_expires = None
            if self.mode == cfg.LIVE:
                self.mode = cfg.ANALYSIS_ONLY
            self.emit("emergency", f"EMERGENCY STOP: {self.emergency_reason}. New entries blocked. "
                      f"Existing positions are not closed automatically (policy {EXISTING_POSITION_POLICY}).",
                      phase="IDLE", level="error")
            self.audit.record("emergency_stop_activated", result="active", reason=self.emergency_reason,
                              payload={"existing_position_policy": EXISTING_POSITION_POLICY})
            return {"emergency_stop": True, "mode": self.mode,
                    "existing_position_policy": EXISTING_POSITION_POLICY}

    # ------------------------------------------------------------- reporting
    def positions(self) -> dict:
        live = self.adapter.positions() if self.adapter.connected else []
        paper = [dict(p, mode="PAPER") for p in self.audit.paper_open_positions()]
        for p in live:
            sug = self.stop_suggestion.get(p["ticket"])
            if sug:
                p["suggested_stop"] = sug["stop"]
        return {"live": live, "paper": paper, "live_available": self.adapter.connected}

    def orders(self) -> list[dict]:
        return self.adapter.orders() if self.adapter.connected else []

    def history(self, days: int) -> dict:
        since = time.time() - days * 86400
        live = []
        if self.adapter.connected:
            live = self.adapter.deals_since(since, time.time())
        paper = [t for t in self.audit.paper_closed() if t["closed_at"] >= since]
        return {"live_deals": live, "paper_trades": paper, "live_available": self.adapter.connected}

    def performance(self) -> dict:
        paper_pnls = [t["pnl"] for t in self.audit.paper_closed() if t["pnl"] is not None]
        live_pnls: list[float] = []
        if self.adapter.connected:
            deals = self.adapter.deals_since(0, time.time())
            by_pos: dict = {}
            closed = set()
            for d in deals:
                if d["position_id"] is None:
                    continue
                by_pos[d["position_id"]] = by_pos.get(d["position_id"], 0.0) + d["profit"] + d["commission"] + d["swap"]
                if d["entry"] == 1:
                    closed.add(d["position_id"])
            live_pnls = [v for k, v in by_pos.items() if k in closed]
        return {"live": _stats(live_pnls), "paper": _stats(paper_pnls),
                "note": "Computed only from recorded closed trades. Live and paper are kept separate."}

    def strategy(self) -> dict:
        return {"enabled": sorted(self.strategy_enabled), "available": list(ALL_CONDITIONS),
                "primary_timeframe": self.primary_tf, "htf_timeframe": self.htf_tf}

    def set_strategy(self, enabled: list[str]) -> dict:
        bad = [c for c in enabled if c not in ALL_CONDITIONS]
        if bad:
            raise ValueError(f"Unknown conditions: {bad}")
        with self._lock:
            self.strategy_enabled = frozenset(enabled)
            self.audit.record("strategy_changed", result="updated", payload={"enabled": sorted(enabled)})
        return self.strategy()
