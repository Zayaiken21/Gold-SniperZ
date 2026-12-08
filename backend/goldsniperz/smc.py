"""Structure detectors: market structure shift (MSS), order blocks, liquidity sweeps,
and a multi-timeframe read.

All functions are pure and look only at closed candles that were already confirmed
when they are evaluated (a swing at index i needs `right` later candles before it
counts). Nothing here reads future bars, so the same input always gives the same answer.
"""
from __future__ import annotations

from .strategy import Candle, Swing, swing_points


def trend_from_swings(highs: list[Swing], lows: list[Swing]) -> str:
    """UP when both highs and lows are rising, DOWN when both fall, otherwise RANGE."""
    if len(highs) >= 2 and len(lows) >= 2:
        if highs[-1].price > highs[-2].price and lows[-1].price > lows[-2].price:
            return "UP"
        if highs[-1].price < highs[-2].price and lows[-1].price < lows[-2].price:
            return "DOWN"
    return "RANGE"


def detect_mss(candles: list[Candle], lookback: int = 60, left: int = 2, right: int = 2) -> dict | None:
    """Most recent market structure shift.

    Bullish MSS: the structure was DOWN (lower highs and lower lows), then a bar closes
    above the latest lower high. Bearish MSS is the mirror image. Unlike a plain BOS,
    the break must reverse an existing trend.
    """
    window = candles[-lookback:]
    if len(window) < left + right + 4:
        return None
    swings = swing_points(window, left, right)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    offset = len(candles) - len(window)

    for j in range(len(window) - 1, 0, -1):
        # Only swings confirmed before bar j are allowed to count.
        ph = [s for s in highs if s.index + right < j]
        pl = [s for s in lows if s.index + right < j]
        if len(ph) < 2 or len(pl) < 2:
            continue
        trend = trend_from_swings(ph, pl)
        prev, cur = window[j - 1], window[j]
        if trend == "DOWN" and prev.close <= ph[-1].price < cur.close:
            return {"direction": "BUY", "level": ph[-1].price, "bar": offset + j, "trend_before": trend}
        if trend == "UP" and prev.close >= pl[-1].price > cur.close:
            return {"direction": "SELL", "level": pl[-1].price, "bar": offset + j, "trend_before": trend}
    return None


def detect_order_block(candles: list[Candle], direction: str, lookback: int = 60,
                       displacement_bars: int = 3) -> dict | None:
    """Most recent unmitigated order block for `direction`.

    Bullish order block: the last bearish candle before a bullish displacement that closes
    above that candle's high. Its zone is that candle's high-low range. It is mitigated once
    a later close trades back below the zone's low.
    """
    n = len(candles)
    start = max(0, n - lookback)
    for k in range(n - 2, start - 1, -1):
        c = candles[k]
        if direction == "BUY" and c.close < c.open:
            found = None
            for j in range(k + 1, min(n, k + 1 + displacement_bars)):
                if candles[j].close > c.high and candles[j].close > candles[j].open:
                    found = j
                    break
            if found is None:
                continue
            mitigated = any(candles[m].close < c.low for m in range(found + 1, n))
            if mitigated:
                continue
            last = candles[-1]
            return _ob_view(k, c.low, c.high, direction, last, mitigated=False)
        if direction == "SELL" and c.close > c.open:
            found = None
            for j in range(k + 1, min(n, k + 1 + displacement_bars)):
                if candles[j].close < c.low and candles[j].close < candles[j].open:
                    found = j
                    break
            if found is None:
                continue
            mitigated = any(candles[m].close > c.high for m in range(found + 1, n))
            if mitigated:
                continue
            last = candles[-1]
            return _ob_view(k, c.low, c.high, direction, last, mitigated=False)
    return None


def _ob_view(index: int, low: float, high: float, direction: str, last: Candle, mitigated: bool) -> dict:
    in_zone = last.low <= high and last.high >= low
    return {"direction": direction, "index": index, "zone_low": low, "zone_high": high,
            "mitigated": mitigated, "in_zone": in_zone}


def liquidity_levels(candles: list[Candle], left: int = 2, right: int = 2,
                     extra_highs: list[float] | None = None,
                     extra_lows: list[float] | None = None) -> dict:
    """Resting liquidity: confirmed swing highs and lows, plus any extra levels (e.g. previous day H/L)."""
    swings = swing_points(candles, left, right)
    highs = [s.price for s in swings if s.kind == "high"] + list(extra_highs or [])
    lows = [s.price for s in swings if s.kind == "low"] + list(extra_lows or [])
    return {"buy_side": sorted(set(highs)), "sell_side": sorted(set(lows))}


def detect_sweep(candles: list[Candle], levels: dict, lookback: int = 5) -> dict | None:
    """Most recent liquidity sweep in the last `lookback` bars.

    A sweep is a wick through a resting level that closes back on the other side of it.
    Sell-side liquidity (lows) swept and closed back above: bullish (BUY).
    Buy-side liquidity (highs) swept and closed back below: bearish (SELL).
    The level that was taken is returned so the signal can say exactly what was swept.
    """
    n = len(candles)
    for j in range(n - 1, max(0, n - lookback) - 1, -1):
        c = candles[j]
        for level in sorted(levels.get("sell_side", []), reverse=True):
            if c.low < level <= c.close:
                return {"direction": "BUY", "level": level, "bar": j, "side": "SELL_SIDE"}
        for level in sorted(levels.get("buy_side", [])):
            if c.high > level >= c.close:
                return {"direction": "SELL", "level": level, "bar": j, "side": "BUY_SIDE"}
    return None


def read_timeframe(candles: list[Candle], extra_highs=None, extra_lows=None) -> dict:
    """Summarise one timeframe: structure, last shift, last sweep and the open order blocks."""
    swings = swing_points(candles)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    mss = detect_mss(candles)
    sweep = detect_sweep(candles, liquidity_levels(candles, extra_highs=extra_highs, extra_lows=extra_lows))
    return {
        "bars": len(candles),
        "trend": trend_from_swings(highs, lows),
        "last_high": highs[-1].price if highs else None,
        "last_low": lows[-1].price if lows else None,
        "mss": mss,
        "sweep": sweep,
        "order_block_buy": detect_order_block(candles, "BUY"),
        "order_block_sell": detect_order_block(candles, "SELL"),
    }


def read_timeframes(series: dict[str, list[Candle]], order=("H1", "M15", "M5", "M1")) -> dict:
    """Read each timeframe separately and report the agreed bias.

    Bias is BUY or SELL only when at least two timeframes agree on trend and the
    higher timeframe is not RANGE. Otherwise it is NEUTRAL. Each timeframe is read on its
    own candles, so a 1-minute sweep and an hourly sweep are reported separately.
    """
    per_tf = {tf: read_timeframe(series.get(tf, [])) for tf in order if tf in series}
    votes = [v["trend"] for v in per_tf.values() if v["trend"] in ("UP", "DOWN")]
    bias = "NEUTRAL"
    htf = per_tf.get(order[0]) if order and order[0] in per_tf else None
    if htf and htf["trend"] in ("UP", "DOWN") and votes.count("UP" if htf["trend"] == "UP" else "DOWN") >= 2:
        bias = "BUY" if htf["trend"] == "UP" else "SELL"
    return {"bias": bias, "timeframes": per_tf}
