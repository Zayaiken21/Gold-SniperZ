"""Neural trade verification: the 18 pre-trade checks.

The backend runs these checks and decides whether an order may proceed. A
trade is blocked if any check is FAILED. WARNING does not block.
Inputs are a snapshot taken by the engine; this module performs no I/O.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from .risk import RiskLimits, SymbolSpec, lot_on_step, reward_to_risk, side_levels_valid

PENDING = "PENDING"
CHECKING = "CHECKING"
PASSED = "PASSED"
FAILED = "FAILED"
WARNING = "WARNING"
STATUSES = (PENDING, CHECKING, PASSED, FAILED, WARNING)

CHECK_NAMES = [
    "MT5 connection verified",
    "Account identity and trading permissions verified",
    "Market data freshness verified",
    "Symbol availability verified",
    "Bid/ask spread checked",
    "Market session checked",
    "Strategy conditions validated",
    "Entry conditions confirmed",
    "Stop-loss calculated and validated",
    "Take-profit calculated and validated",
    "Position sizing calculated",
    "Risk per trade checked",
    "Existing exposure checked",
    "Margin availability checked",
    "Daily drawdown limit checked",
    "Duplicate order prevention checked",
    "Broker volume constraints checked",
    "Execution parameters validated",
]


@dataclass
class CheckResult:
    id: int
    name: str
    status: str
    reason: str

    def to_dict(self) -> dict:
        return {"id": self.id, "name": self.name, "status": self.status, "reason": self.reason}


@dataclass
class TradeContext:
    symbol: str
    side: str
    mt5_connected: bool
    mt5_error: str | None
    account_login: str | None
    allowed_logins: tuple
    trade_allowed: bool
    account_currency: str
    equity: float
    free_margin: float
    spec: SymbolSpec | None
    bid: float | None
    ask: float | None
    quote_time: int | None
    now: int
    quote_max_age: float
    session_active: set
    limits: RiskLimits
    weekday_open: bool
    signal_direction: str | None
    signal_valid: bool
    signal_age: float | None
    signal_max_age: float
    entry: float | None
    stop: float
    target: float
    risk_pct_requested: float
    lot: float
    sizing_ok: bool
    sizing_reason: str
    risk_money: float
    margin_required: float | None
    margin_level_after: float | None
    open_positions: list = field(default_factory=list)   # dicts: symbol, side, volume
    pending_orders: list = field(default_factory=list)   # dicts: symbol, side
    daily_pnl_pct: float = 0.0
    drawdown_pct: float = 0.0
    emergency_stop: bool = False
    market_note: str = ""
    mode: str = "ANALYSIS_ONLY"
    deviation_points: int = 0


def _ok(reason="ok"):
    return PASSED, reason


def _fail(reason):
    return FAILED, reason


def check_connection(c: TradeContext):
    if not c.mt5_connected:
        return _fail(f"MT5 is not connected: {c.mt5_error or 'no verified terminal connection'}")
    return _ok("Terminal connection verified")


def check_account(c: TradeContext):
    if not c.mt5_connected:
        return _fail("Not evaluated: MT5 disconnected")
    if c.allowed_logins and str(c.account_login) not in c.allowed_logins:
        return _fail("Connected account is not in NT369_ALLOWED_LOGINS")
    if not c.trade_allowed:
        return _fail("Account or terminal does not permit automated trading")
    return _ok(f"Account {c.account_login} permits trading")


def check_freshness(c: TradeContext):
    if c.quote_time is None or c.bid is None or c.ask is None:
        return _fail("No quote available")
    age = c.now - c.quote_time
    # Fail on a quote that is too old OR too far in the future (clock mismatch).
    if abs(age) > c.quote_max_age:
        return _fail(f"Quote time is {age:+.0f}s from this PC's clock (limit ±{c.quote_max_age:.0f}s). "
                     "If the quote is old, MT5 is not receiving ticks for this symbol: check it is in Market Watch and "
                     "the terminal is connected. If the gap is a whole number of hours, check NT369_BROKER_UTC_OFFSET_HOURS.")
    return _ok(f"Quote is {age:.0f}s old")


def check_symbol(c: TradeContext):
    if c.spec is None:
        return _fail(f"{c.symbol} is not available on this broker or not selected in Market Watch")
    return _ok(f"{c.spec.name} available")


def check_spread(c: TradeContext):
    if c.spec is None or c.bid is None or c.ask is None:
        return _fail("Spread not available")
    if c.ask <= c.bid:
        return _fail(f"Invalid quote: ask {c.ask} is not above bid {c.bid}")
    spread_points = (c.ask - c.bid) / c.spec.point
    if spread_points > c.limits.max_spread_points:
        return _fail(f"Spread {spread_points:.1f} points exceeds limit {c.limits.max_spread_points:.1f}")
    return _ok(f"Spread {spread_points:.1f} points")


def check_session(c: TradeContext):
    if not c.weekday_open:
        return _fail(c.market_note or "Market closed.")
    allowed = set(c.limits.allowed_sessions)
    if allowed and not (c.session_active & allowed):
        return _fail(f"No allowed session active (active: {sorted(c.session_active) or 'none'})")
    return _ok(f"Active session(s): {sorted(c.session_active) or 'none'}")


def check_strategy(c: TradeContext):
    if c.signal_direction is None:
        return _fail("No strategy signal; run analysis first")
    if c.signal_direction != c.side:
        return _fail(f"Latest signal is {c.signal_direction}, order is {c.side}")
    if not c.signal_valid:
        return _fail("Latest signal has unmet or unevaluable enabled conditions")
    if c.signal_age is None or c.signal_age > c.signal_max_age:
        return _fail(f"Signal is stale (limit {c.signal_max_age:.0f}s); re-run analysis")
    return _ok("Signal valid and fresh")


def check_entry(c: TradeContext):
    if c.entry is None:
        return _fail("No entry price")
    expected = c.ask if c.side == "BUY" else c.bid
    if expected is None or abs(c.entry - expected) > 1e-9:
        return _fail("Entry does not match the current quote side")
    return _ok(f"Entry {c.entry} matches current quote")


def check_stop(c: TradeContext):
    if c.entry is None or c.spec is None:
        return _fail("Cannot validate stop without entry and symbol data")
    valid, reason = side_levels_valid(c.side, c.entry, c.stop, c.target)
    if not valid:
        return _fail(reason)
    distance_points = abs(c.entry - c.stop) / c.spec.point
    if distance_points < c.spec.stops_level_points:
        return _fail(f"Stop {distance_points:.0f} points is inside broker minimum {c.spec.stops_level_points}")
    return _ok(f"Stop {distance_points:.0f} points")


def check_target(c: TradeContext):
    if c.entry is None:
        return _fail("Cannot validate target without entry")
    valid, reason = side_levels_valid(c.side, c.entry, c.stop, c.target)
    if not valid:
        return _fail(reason)
    rr = reward_to_risk(c.entry, c.stop, c.target)
    if rr < c.limits.min_rr:
        return _fail(f"Reward-to-risk {rr:.2f} is below minimum {c.limits.min_rr:.2f}")
    return _ok(f"Reward-to-risk {rr:.2f}")


def check_sizing(c: TradeContext):
    if not c.sizing_ok:
        return _fail(c.sizing_reason)
    return _ok(f"Lot {c.lot}")


def check_risk_per_trade(c: TradeContext):
    limit = c.limits.risk_for(c.mode)
    if c.risk_pct_requested > limit:
        return _fail(f"Requested risk {c.risk_pct_requested}% exceeds the {c.mode} limit {limit}%")
    if not c.sizing_ok or c.equity <= 0:
        return _fail("Risk cannot be computed")
    actual = c.risk_money / c.equity * 100.0
    if actual > limit + 1e-9:
        return _fail(f"Actual risk {actual:.3f}% exceeds the {c.mode} limit {limit}%")
    return _ok(f"Risk {actual:.3f}% of equity ({c.risk_money:.2f} {c.account_currency})")


def check_exposure(c: TradeContext):
    count = len(c.open_positions)
    if count >= c.limits.max_open_positions:
        return _fail(f"{count} open positions; limit {c.limits.max_open_positions}")
    total = sum(float(p.get("volume", 0.0)) for p in c.open_positions) + c.lot
    if total > c.limits.max_total_lots + 1e-9:
        return _fail(f"Total exposure would be {total:.2f} lots; limit {c.limits.max_total_lots:.2f}")
    return _ok(f"{count} open, exposure after order {total:.2f} lots")


def check_margin(c: TradeContext):
    if c.margin_required is None:
        return _fail("Required margin could not be calculated by the broker")
    if c.margin_required > c.free_margin:
        return _fail(f"Required margin {c.margin_required:.2f} exceeds free margin {c.free_margin:.2f}")
    if c.margin_level_after is None:
        return WARNING, "Post-trade margin level unavailable"
    if c.margin_level_after < c.limits.min_margin_level_after_pct:
        return WARNING, (
            f"Post-trade margin level {c.margin_level_after:.0f}% is below "
            f"{c.limits.min_margin_level_after_pct:.0f}%"
        )
    return _ok(f"Post-trade margin level {c.margin_level_after:.0f}%")


def check_drawdown(c: TradeContext):
    if c.daily_pnl_pct <= -c.limits.max_daily_loss_pct:
        return _fail(f"Daily P/L {c.daily_pnl_pct:.2f}% breaches daily loss limit -{c.limits.max_daily_loss_pct}%")
    if c.drawdown_pct >= c.limits.max_drawdown_pct:
        return _fail(f"Account drawdown {c.drawdown_pct:.2f}% breaches limit {c.limits.max_drawdown_pct}%")
    return _ok(f"Daily {c.daily_pnl_pct:.2f}%, drawdown {c.drawdown_pct:.2f}%")


def check_duplicate(c: TradeContext):
    for p in c.open_positions:
        if p.get("symbol") == c.symbol and p.get("side") == c.side:
            return _fail(f"An open {c.side} {c.symbol} position already exists")
    for o in c.pending_orders:
        if o.get("symbol") == c.symbol and o.get("side") == c.side:
            return _fail(f"A pending {c.side} {c.symbol} order already exists")
    return _ok("No duplicate position or order")


def check_volume(c: TradeContext):
    if c.spec is None:
        return _fail("Symbol data unavailable")
    if c.lot < c.spec.volume_min or c.lot > c.spec.volume_max:
        return _fail(f"Lot {c.lot} outside broker range {c.spec.volume_min}-{c.spec.volume_max}")
    if not lot_on_step(c.lot, c.spec):
        return _fail(f"Lot {c.lot} is not a multiple of step {c.spec.volume_step}")
    return _ok(f"Lot {c.lot} within broker constraints")


def check_execution(c: TradeContext):
    if c.emergency_stop:
        return _fail("Emergency stop is active: new entries are blocked")
    if c.deviation_points > c.limits.max_slippage_points:
        return _fail(f"Slippage tolerance {c.deviation_points} exceeds limit {c.limits.max_slippage_points}")
    if c.mode == "ANALYSIS_ONLY":
        return WARNING, "Analysis-only mode: orders cannot be placed"
    return _ok(f"Mode {c.mode}")


_CHECKS = [
    check_connection, check_account, check_freshness, check_symbol, check_spread, check_session,
    check_strategy, check_entry, check_stop, check_target, check_sizing, check_risk_per_trade,
    check_exposure, check_margin, check_drawdown, check_duplicate, check_volume, check_execution,
]


def run_checks(context: TradeContext) -> list[CheckResult]:
    results = []
    for i, (name, fn) in enumerate(zip(CHECK_NAMES, _CHECKS), start=1):
        status, reason = fn(context)
        results.append(CheckResult(i, name, status, reason))
    return results


def summarise(results: list[CheckResult]) -> dict:
    failed = [r for r in results if r.status == FAILED]
    warnings = [r for r in results if r.status == WARNING]
    return {
        "can_execute": not failed,
        "failed": [r.to_dict() for r in failed],
        "warnings": [r.to_dict() for r in warnings],
        "passed_count": sum(1 for r in results if r.status == PASSED),
        "total": len(results),
    }
