"""Strategy engine: market-structure conditions computed from real candles.

Every condition reports met=True, met=False, or met=None when it cannot be
evaluated (missing data, or the condition is not implemented in this build).
A signal is produced only when a direction exists and every *enabled* condition
is met=True. Unimplemented conditions therefore block signals rather than pass.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone

IMPLEMENTED = {
    "MARKET_STRUCTURE",
    "BOS",
    "FVG",
    "PREMIUM_DISCOUNT",
    "PREV_DAY_HL",
    "SESSION",
    "MTF_CONFIRMATION",
    "MSS",
    "ORDER_BLOCK",
    "LIQUIDITY_SWEEP",
}
NOT_IMPLEMENTED: set[str] = set()
ALL_CONDITIONS = tuple(sorted(IMPLEMENTED | NOT_IMPLEMENTED))
DEFAULT_ENABLED = frozenset(
    {"MARKET_STRUCTURE", "BOS", "FVG", "PREMIUM_DISCOUNT", "PREV_DAY_HL", "SESSION", "MTF_CONFIRMATION"}
)

# Session windows in New York time (Eastern, with daylight saving). Broker session specs vary, so these are defaults.
# Asian wraps past midnight, so 17:00 to 03:00 has no gap with London and New York.
SESSION_WINDOWS_NY = {"ASIAN": (17.0, 3.0), "LONDON": (3.0, 12.0), "NEW_YORK": (8.0, 17.0)}


@dataclass(frozen=True)
class Candle:
    time: int  # unix seconds, UTC
    open: float
    high: float
    low: float
    close: float


@dataclass(frozen=True)
class Swing:
    index: int
    price: float
    kind: str  # "high" or "low"


@dataclass
class Condition:
    name: str
    met: bool | None
    detail: str


@dataclass
class Signal:
    symbol: str
    timeframe: str
    direction: str | None          # "BUY", "SELL" or None
    conditions: list[Condition] = field(default_factory=list)
    stop_reference: float | None = None   # swing level the stop should sit beyond
    generated_at: int = 0

    @property
    def valid(self) -> bool:
        # self.conditions only ever holds *enabled* conditions (see evaluate()).
        return (
            self.direction is not None
            and len(self.conditions) > 0
            and all(c.met is True for c in self.conditions)
        )

    def to_dict(self) -> dict:
        return {
            "symbol": self.symbol,
            "timeframe": self.timeframe,
            "direction": self.direction,
            "valid": self.valid,
            "stop_reference": self.stop_reference,
            "generated_at": self.generated_at,
            "conditions": [
                {"name": c.name, "met": c.met, "detail": c.detail} for c in self.conditions
            ],
        }


def session_flags(ts: int) -> set[str]:
    from .nytime import ny_datetime
    dt = ny_datetime(ts)
    hour = dt.hour + dt.minute / 60.0
    def inside(start: float, end: float) -> bool:
        return start <= hour < end if start < end else (hour >= start or hour < end)
    return {name for name, (start, end) in SESSION_WINDOWS_NY.items() if inside(start, end)}


def swing_points(candles: list[Candle], left: int = 2, right: int = 2) -> list[Swing]:
    """Fractal swings. A swing is only confirmed once `right` later candles exist."""
    out: list[Swing] = []
    for i in range(left, len(candles) - right):
        c = candles[i]
        neighbours = candles[i - left:i] + candles[i + 1:i + right + 1]
        if all(c.high > n.high for n in neighbours):
            out.append(Swing(i, c.high, "high"))
        if all(c.low < n.low for n in neighbours):
            out.append(Swing(i, c.low, "low"))
    return out


def detect_bos(candles: list[Candle], lookback: int = 30, right: int = 2):
    """Most recent break of structure within `lookback` bars.

    A bar j breaks structure when its close moves beyond the latest swing that was
    already *confirmed* by bar j (no lookahead). The impulse leg from the broken swing
    to the break bar is returned so premium/discount can be measured on it.
    """
    n = len(candles)
    if n < 6:
        return None
    swings = swing_points(candles, right=right)
    event = None
    for j in range(max(0, n - lookback), n):
        prior_highs = [s for s in swings if s.kind == "high" and s.index < j - right]
        prior_lows = [s for s in swings if s.kind == "low" and s.index < j - right]
        if prior_highs and candles[j].close > prior_highs[-1].price:
            event = (j, "BUY", prior_highs[-1])
        elif prior_lows and candles[j].close < prior_lows[-1].price:
            event = (j, "SELL", prior_lows[-1])
    if event is None:
        return None
    j, direction, level = event
    leg = candles[level.index:j + 1]
    return {
        "direction": direction,
        "level": level.price,
        "bar": j,
        "impulse_low": min(c.low for c in leg),
        "impulse_high": max(c.high for c in leg),
    }


def detect_fvg(candles: list[Candle], lookback: int = 20, direction: str | None = None):
    """Most recent three-candle fair value gap within `lookback` bars.

    With `direction` set, only gaps in that direction count, so an older aligned gap is
    still found even when a newer opposing gap exists.
    """
    start = max(2, len(candles) - lookback)
    for i in range(len(candles) - 1, start - 1, -1):
        first, third = candles[i - 2], candles[i]
        if direction in (None, "BUY") and first.high < third.low:
            return {"direction": "BUY", "bottom": first.high, "top": third.low, "bar": i}
        if direction in (None, "SELL") and first.low > third.high:
            return {"direction": "SELL", "bottom": third.high, "top": first.low, "bar": i}
    return None


def premium_discount(candles: list[Candle], bos):
    """Equilibrium of the impulse leg that broke structure. Longs want discount, shorts premium."""
    if bos is None:
        return None
    hi, lo = bos["impulse_high"], bos["impulse_low"]
    if hi <= lo:
        return None
    equilibrium = (hi + lo) / 2.0
    close = candles[-1].close
    return {"zone": "PREMIUM" if close > equilibrium else "DISCOUNT", "equilibrium": equilibrium}


def previous_day_levels(daily: list[Candle]):
    """The last *completed* daily candle is the one before the current (possibly open) day."""
    if len(daily) < 2:
        return None
    prev = daily[-2]
    return {"high": prev.high, "low": prev.low}


def evaluate(
    symbol: str,
    primary_tf: str,
    htf_tf: str,
    candles: dict[str, list[Candle]],
    enabled: frozenset[str],
    now_ts: int,
    allowed_sessions: tuple = ("ASIAN", "LONDON", "NEW_YORK"),
) -> Signal:
    """Evaluate enabled conditions on the primary timeframe, confirmed by the higher timeframe."""
    signal = Signal(symbol=symbol, timeframe=primary_tf, direction=None, generated_at=now_ts)
    primary = candles.get(primary_tf, [])
    htf = candles.get(htf_tf, [])
    daily = candles.get("D1", [])

    swings = swing_points(primary)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    bos = detect_bos(primary) if primary else None
    direction = bos["direction"] if bos else None
    signal.direction = direction
    if bos:
        signal.stop_reference = lows[-1].price if direction == "BUY" and lows else (
            highs[-1].price if direction == "SELL" and highs else None
        )

    def add(name: str, met, detail: str) -> None:
        if name in enabled:
            signal.conditions.append(Condition(name, met, detail))

    if "MARKET_STRUCTURE" in enabled:
        ok = bool(highs) and bool(lows)
        add("MARKET_STRUCTURE", ok, f"{len(highs)} confirmed highs, {len(lows)} confirmed lows on {primary_tf}"
            if primary else f"No {primary_tf} candles available")

    if bos:
        broken = "swing high" if bos["direction"] == "BUY" else "swing low"
        bos_detail = f"Close beyond last {broken} at {bos['level']:.5f}"
    else:
        bos_detail = "No break of structure in the last 30 bars"
    add("BOS", bos is not None, bos_detail)

    fvg = detect_fvg(primary, direction=direction) if primary and direction else None
    add(
        "FVG",
        fvg is not None and direction is not None and fvg["direction"] == direction,
        f"{fvg['direction']} FVG {fvg['bottom']:.5f}-{fvg['top']:.5f}" if fvg
        else "No fair value gap in the last 20 bars",
    )

    pd = premium_discount(primary, bos)
    if direction is None or pd is None:
        pd_met, pd_detail = False, "Premium/discount needs a break of structure"
    else:
        wanted = "DISCOUNT" if direction == "BUY" else "PREMIUM"
        pd_met = pd["zone"] == wanted
        pd_detail = f"Price in {pd['zone']} of the break leg (equilibrium {pd['equilibrium']:.5f}); {direction} needs {wanted}"
    add("PREMIUM_DISCOUNT", pd_met, pd_detail)

    prev = previous_day_levels(daily)
    close = primary[-1].close if primary else None
    if prev is None or close is None or direction is None:
        pdhl_met, pdhl_detail = False, "Needs daily candles and a BOS direction"
    elif direction == "BUY":
        pdhl_met = close > prev["high"]
        pdhl_detail = f"Close {close:.5f} vs previous day high {prev['high']:.5f}"
    else:
        pdhl_met = close < prev["low"]
        pdhl_detail = f"Close {close:.5f} vs previous day low {prev['low']:.5f}"
    add("PREV_DAY_HL", pdhl_met, pdhl_detail)

    sessions_now = session_flags(now_ts)
    allowed = set(allowed_sessions)
    add(
        "SESSION",
        bool(sessions_now & allowed),
        f"Active: {', '.join(sorted(sessions_now)) or 'none'}; allowed: {', '.join(sorted(allowed)) or 'none'}",
    )

    if htf:
        htf_bos = detect_bos(htf)
        mtf_met = htf_bos is not None and direction is not None and htf_bos["direction"] == direction
        mtf_detail = (f"{htf_tf} BOS {htf_bos['direction']}" if htf_bos else f"No {htf_tf} BOS")
    else:
        mtf_met, mtf_detail = None, f"No {htf_tf} candles available"
    add("MTF_CONFIRMATION", mtf_met, mtf_detail)

    # Structure detectors from smc.py. Imported here to avoid a circular import.
    from .smc import detect_mss, detect_order_block, detect_sweep, liquidity_levels

    if direction is not None and primary:
        mss = detect_mss(primary)
        add("MSS", bool(mss) and mss["direction"] == direction,
            f"{mss['direction']} shift through {mss['level']:.5f} after {mss['trend_before']} structure"
            if mss else f"No market structure shift on {primary_tf} in the last 60 bars")

        ob = detect_order_block(primary, direction)
        if ob is None:
            ob_met, ob_detail = False, f"No unmitigated {direction} order block on {primary_tf}"
        elif ob["in_zone"]:
            ob_met = True
            ob_detail = f"Price inside {direction} order block {ob['zone_low']:.5f}-{ob['zone_high']:.5f}"
        else:
            ob_met = False
            ob_detail = f"{direction} order block {ob['zone_low']:.5f}-{ob['zone_high']:.5f} not reached yet"
        add("ORDER_BLOCK", ob_met, ob_detail)

        extra_h = [prev["high"]] if prev else None
        extra_l = [prev["low"]] if prev else None
        sweep = detect_sweep(primary, liquidity_levels(primary, extra_highs=extra_h, extra_lows=extra_l))
        if sweep is None:
            sw_met, sw_detail = False, f"No liquidity sweep on {primary_tf} in the last 5 bars"
        else:
            sw_met = sweep["direction"] == direction
            sw_detail = (f"Swept {sweep['side'].replace('_', ' ').lower()} at {sweep['level']:.5f} "
                         f"and closed back: {sweep['direction']}")
        add("LIQUIDITY_SWEEP", sw_met, sw_detail)
    else:
        for name in ("MSS", "ORDER_BLOCK", "LIQUIDITY_SWEEP"):
            add(name, False, "Needs a break of structure first")

    for name in sorted(enabled & NOT_IMPLEMENTED):
        add(name, None, "Not implemented in this build; signals are blocked while this is enabled")

    return signal
