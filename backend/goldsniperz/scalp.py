"""Scalp rule (v2): trade with the M15 direction, on a 15-minute or 5-minute liquidity trap or a 5-minute pullback.

Hard gates, all required for a setup to be valid:
  1. M15 is trending (its direction is the trade direction).
  2. H1 is not trending against M15. H1 may range.
  3. Entry trigger, one of:
       a. Liquidity trap: M15 or M5 wicks through its most recent swing low (BUY) or high (SELL) and closes back,
          then M5 or M1 shifts structure in the trade direction after the sweep.
       b. 5-minute pullback: price retraces 38.2% to 78.6% of the last M5 impulse, then M5 structure resumes.
  4. Premium/discount: a BUY enters in discount of the M15 break leg, a SELL in premium.
  5. Target: the nearest opposing liquidity or equilibrium on M15, M5 or H1 that pays at least min_reward_risk.

Soft confluences (counted and shown, never block a trade): H1 agrees, M5 agrees, M1 agrees, the stop sits
on a swing level, and reward:risk of 2 or better.

The stop sits just beyond the sweep or pullback extreme, with a small buffer from the average M5 bar range.
Pure functions over closed candles. The last candle of each series is the latest closed bar. Nothing here places an order.
"""
from __future__ import annotations

from .smc import detect_mss, detect_sweep, liquidity_levels, read_timeframe
from .strategy import Candle, detect_bos, premium_discount, swing_points

TOLERANCE = 1e-9
TREND_TO_DIRECTION = {"UP": "BUY", "DOWN": "SELL"}
STOP_BUFFER_RANGE = 0.2     # stop sits this fraction of the average M5 bar range beyond the extreme
RANGE_BARS = 14             # bars used for the average M5 range
TOUCH_RANGES = 1.5          # a stop within this many average M5 ranges of a swing counts as sitting on it
SCORE_RR = 2.0              # soft confluence: reward:risk of at least this
SWEEP_LOOKBACK = 8
REGIME_BARS = 12            # M15 bars used to judge trend versus sideways
SIDEWAYS_EFFICIENCY = 0.30  # below this, M15 is chopping sideways: pullbacks and retests are not traded
BREAKOUT_WINDOW = 24        # M5 bars in which the strong break must have happened
BREAKOUT_STRONG_RANGE = 0.5 # the break must close this many average M5 ranges beyond the level
CHART_TIMEFRAMES = ("M1", "M5", "M15", "H1")
CONTINUATION_BARS = 12       # M5 bars in which the latest swing must have been broken
LEVEL_RECENT_M1_BARS = 30    # M1 bars searched for a level reaction
NO_ZONE_SETUPS = ("CONTINUATION", "BREAKOUT_RETEST")   # these trade with the move, so premium and discount do not gate them
TF_ORDER = ("H1", "M15", "M5", "M1")


def _cond(name: str, met: bool, detail: str) -> dict:
    return {"name": name, "met": met, "detail": detail}


def _result(valid: bool, reason: str, conditions: list[dict], **extra) -> dict:
    out = {"valid": valid, "reason": reason, "conditions": conditions, "direction": None,
           "entry": None, "stop": None, "target": None, "reward_risk": None, "score": 0, "confluences": []}
    out.update(extra)
    return out


def _avg_range(candles: list[Candle], n: int = RANGE_BARS) -> float:
    recent = candles[-n:]
    if not recent:
        return 0.0
    return sum(c.high - c.low for c in recent) / len(recent)


def _merged_levels(series: dict[str, list[Candle]]) -> dict:
    """Liquidity on H1, M15 and M5 together, so a target can come from any of them."""
    buy, sell = [], []
    for tf in ("H1", "M15", "M5"):
        if series.get(tf):
            lv = liquidity_levels(series[tf])
            buy += lv["buy_side"]
            sell += lv["sell_side"]
    return {"buy_side": sorted(set(buy)), "sell_side": sorted(set(sell))}




def pullback_setup(m5: list[Candle], bias: str) -> dict | None:
    """5-minute continuation or retracement. Price pulls back 38.2% to 78.6% into the last M5 impulse,
    the pullback low (BUY) or high (SELL) is the stop, and M5 structure must resume in the trade direction
    after that extreme. Read-only; returns None when any part is missing."""
    swings = swing_points(m5)
    if bias == "BUY":
        highs = [x for x in swings if x.kind == "high"]
        lows = [x for x in swings if x.kind == "low"]
        if not highs:
            return None
        top = highs[-1]
        below = [x for x in lows if x.index < top.index]
        if not below:
            return None
        bottom = below[-1]
        impulse = top.price - bottom.price
        if impulse <= TOLERANCE:
            return None
        after = m5[top.index + 1:]
        if not after:
            return None
        low_bar = min(range(top.index + 1, len(m5)), key=lambda i: m5[i].low)
        retrace = (top.price - m5[-1].close) / impulse
        stop = m5[low_bar].low
        mss = detect_mss(m5)
        resumed = mss is not None and mss["direction"] == "BUY" and mss["bar"] > low_bar
        detail = f"pulled back into the M5 impulse {bottom.price:.5f} to {top.price:.5f}"
        resume = f"M5 structure shifted up at bar {mss['bar']}" if resumed else "no M5 structure shift after the low"
    else:
        lows = [x for x in swings if x.kind == "low"]
        highs = [x for x in swings if x.kind == "high"]
        if not lows:
            return None
        bottom = lows[-1]
        above = [x for x in highs if x.index < bottom.index]
        if not above:
            return None
        top = above[-1]
        impulse = top.price - bottom.price
        if impulse <= TOLERANCE:
            return None
        high_bar = max(range(bottom.index + 1, len(m5)), key=lambda i: m5[i].high)
        retrace = (m5[-1].close - bottom.price) / impulse
        stop = m5[high_bar].high
        mss = detect_mss(m5)
        resumed = mss is not None and mss["direction"] == "SELL" and mss["bar"] > high_bar
        detail = f"pulled back into the M5 impulse {top.price:.5f} to {bottom.price:.5f}"
        resume = f"M5 structure shifted down at bar {mss['bar']}" if resumed else "no M5 structure shift after the high"
    if not resumed:
        return None
    return {"stop": stop, "detail": detail, "resume": resume, "impulse": impulse}


def pick_target(direction: str, entry: float, stop: float, m15: list[Candle], levels: dict,
                min_reward_risk: float) -> float | None:
    """The nearest target that still pays at least min_reward_risk: M15 equilibrium, or opposing liquidity
    on H1, M15 or M5. Closer targets get hit more often; the reward gate keeps them worth taking."""
    pd = zone_leg(m15)
    candidates: list[float] = []
    if pd is not None:
        eq = pd["equilibrium"]
        if (direction == "BUY" and eq > entry) or (direction == "SELL" and eq < entry):
            candidates.append(eq)
    if direction == "BUY":
        candidates += [p for p in levels["buy_side"] if p > entry]
        candidates.sort()
    else:
        candidates += [p for p in levels["sell_side"] if p < entry]
        candidates.sort(reverse=True)
    risk = abs(entry - stop)
    if risk <= TOLERANCE:
        return None
    for target in candidates:
        if abs(target - entry) / risk >= min_reward_risk:
            return target
    # Nothing pays enough: report the farthest level, so the reward-to-risk gate shows the best available.
    return candidates[-1] if candidates else None


LEVEL_RECENT_BARS = 6   # an M5 bar this recent must have reached the level


def _level_reaction(series: dict[str, list[Candle]], reads: dict, bias: str) -> dict | None:
    """Price reacted at support (BUY) or resistance (SELL): a recent M5 or M1 bar reached a swing level on M15,
    M5 or M1, and then M5 or M1 shifted structure in the trade direction after that bar. This trades the level
    itself, so it does not need price in premium or discount."""
    m5, m1 = series["M5"], series["M1"]
    band = TOUCH_RANGES * _avg_range(m5)
    if band <= TOLERANCE:
        return None
    kind = "low" if bias == "BUY" else "high"
    levels = sorted({x.price for tf in ("M15", "M5", "M1") for x in swing_points(series[tf]) if x.kind == kind})
    scans = (("M5", m5, LEVEL_RECENT_BARS), ("M1", m1, LEVEL_RECENT_M1_BARS))
    for reaction_tf, bars, recent in scans:
        for i in range(len(bars) - 1, max(0, len(bars) - recent) - 1, -1):
            bar = bars[i]
            extreme = bar.low if bias == "BUY" else bar.high
            for level in levels:
                if abs(extreme - level) > band:
                    continue
                confirm_tf = _confirmation(series, reads, bias, bar.time)
                if confirm_tf is not None:
                    return {"level": level, "extreme": extreme, "confirm_tf": confirm_tf, "reaction_tf": reaction_tf}
    return None


def zone_leg(m15: list[Candle]) -> dict | None:
    """The M15 leg that sets premium and discount: the latest confirmed swing high (red) and swing low (green).
    Yellow is the midpoint of these same two lines, so it always sits between red and green."""
    high, low = m15_swing_extremes(m15)
    if high is None or low is None or high - low <= TOLERANCE:
        return None
    return {"equilibrium": (high + low) / 2.0, "high": high, "low": low}


def _find_sweep(candles: list[Candle], bias: str, tf: str, lookback: int) -> dict | None:
    """A wick through the most recent swing that closes back through it, on the trade side."""
    read = read_timeframe(candles)
    expected = read["last_low"] if bias == "BUY" else read["last_high"]
    if expected is None:
        return None
    sweep = detect_sweep(candles, liquidity_levels(candles), lookback=lookback)
    if not sweep or sweep["direction"] != bias or abs(sweep["level"] - expected) > TOLERANCE:
        return None
    bar = candles[sweep["bar"]]
    return {"tf": tf, "level": sweep["level"], "time": bar.time,
            "extreme": bar.low if bias == "BUY" else bar.high}


def _confirmation(series: dict[str, list[Candle]], reads: dict, bias: str, sweep_time: int) -> str | None:
    """The first lower timeframe (M5, then M1) that shifted structure in the trade direction after the sweep."""
    for tf in ("M5", "M1"):
        mss = reads[tf]["mss"]
        if mss and mss["direction"] == bias and series[tf][mss["bar"]].time > sweep_time:
            return tf
    return None


def m15_regime(m15: list[Candle], n: int = REGIME_BARS) -> dict:
    """Kaufman efficiency over the last n M15 closes: near 1.0 is a straight move, near 0 is chop.
    Sideways M15 means pullbacks and breakout retests are not traded. Range edges still are."""
    if len(m15) < n + 1:
        return {"kind": "UNKNOWN", "efficiency": None}
    closes = [c.close for c in m15[-(n + 1):]]
    path = sum(abs(closes[i] - closes[i - 1]) for i in range(1, len(closes)))
    if path <= TOLERANCE:
        return {"kind": "SIDEWAYS", "efficiency": 0.0}
    eff = abs(closes[-1] - closes[0]) / path
    return {"kind": "SIDEWAYS" if eff < SIDEWAYS_EFFICIENCY else "TREND", "efficiency": round(eff, 2)}


def _retest_at(m5: list[Candle], level, bias: str, strong: float, band: float) -> dict | None:
    """Does this one swing level show a strong break, a return to it, and a resumption? Read-only."""
    up = bias == "BUY"
    if up:
        broke = [i for i in range(level.index + 1, len(m5)) if m5[i].close >= level.price + strong]
    else:
        broke = [i for i in range(level.index + 1, len(m5)) if m5[i].close <= level.price - strong]
    if not broke or broke[0] < len(m5) - BREAKOUT_WINDOW or broke[0] + 1 >= len(m5):
        return None
    span = range(broke[0] + 1, len(m5))
    if up:
        retest_bar = min(span, key=lambda i: m5[i].low)
        retest_low = m5[retest_bar].low
        if retest_low > level.price + band or m5[-1].close < level.price:
            return None   # never came back to the level, or closed back below it
        push = max(m5[i].high for i in range(broke[0], retest_bar))
        resumed = retest_bar < len(m5) - 1 and m5[-1].close > push
        stop = min(level.price, retest_low)
        detail = f"broke {level.price:.5f} by a clear margin, came back to {retest_low:.5f} and held above"
        resume = (f"M5 closed back above the push high {push:.5f}" if resumed
                  else "M5 has not closed back above the push high yet")
    else:
        retest_bar = max(span, key=lambda i: m5[i].high)
        retest_high = m5[retest_bar].high
        if retest_high < level.price - band or m5[-1].close > level.price:
            return None
        push = min(m5[i].low for i in range(broke[0], retest_bar))
        resumed = retest_bar < len(m5) - 1 and m5[-1].close < push
        stop = max(level.price, retest_high)
        detail = f"broke {level.price:.5f} by a clear margin, came back to {retest_high:.5f} and held below"
        resume = (f"M5 closed back below the push low {push:.5f}" if resumed
                  else "M5 has not closed back below the push low yet")
    if not resumed:
        return None
    return {"stop": stop, "level": level.price, "detail": detail, "resume": resume}


def breakout_retest(m5: list[Candle], bias: str) -> dict | None:
    """Strong break of a swing level, a pullback back to it, then M5 resumes. Every swing in the window is
    tried from the latest back, so the first level with a full break, return and resumption is used."""
    if len(m5) < 20:
        return None
    avg = _avg_range(m5)
    if avg <= TOLERANCE:
        return None
    band = TOUCH_RANGES * avg
    strong = BREAKOUT_STRONG_RANGE * avg
    want = "high" if bias == "BUY" else "low"
    for level in reversed([x for x in swing_points(m5) if x.kind == want]):
        hit = _retest_at(m5, level, bias, strong, band)
        if hit is not None:
            return hit
    return None


def continuation_setup(m5: list[Candle], bias: str) -> dict | None:
    """Continuation after a move: M5 has already broken its latest swing in the trade direction, recently,
    and price is still holding beyond it. Entry is at market, stop beyond the pullback extreme since the break.
    Read-only. Premium and discount do not gate it: it trades with the move, not against it."""
    if len(m5) < 20:
        return None
    avg = _avg_range(m5)
    if avg <= TOLERANCE:
        return None
    strong = BREAKOUT_STRONG_RANGE * avg
    want = "high" if bias == "BUY" else "low"
    for level in reversed([x for x in swing_points(m5) if x.kind == want]):
        if bias == "BUY":
            broke = [i for i in range(level.index + 1, len(m5)) if m5[i].close >= level.price + strong]
            holding = m5[-1].close >= level.price
        else:
            broke = [i for i in range(level.index + 1, len(m5)) if m5[i].close <= level.price - strong]
            holding = m5[-1].close <= level.price
        if not broke or broke[0] < len(m5) - CONTINUATION_BARS or not holding:
            continue
        since = range(broke[0], len(m5))
        if bias == "BUY":
            stop = min(m5[i].low for i in since)
            detail = f"M5 broke {level.price:.5f} {len(m5) - 1 - broke[0]} bars ago and is still holding above it"
        else:
            stop = max(m5[i].high for i in since)
            detail = f"M5 broke {level.price:.5f} {len(m5) - 1 - broke[0]} bars ago and is still holding below it"
        return {"stop": stop, "level": level.price, "detail": detail}
    return None


def focus_timeframe(setup: str | None) -> str:
    """The chart timeframe for what the agent is watching: a sweep or level reaction uses its own timeframe
    (SWEEP_M5 becomes M5, LEVEL_M1 becomes M1), pullbacks and breakout retests use M5, and M15 while only watching."""
    if not setup:
        return "M15"
    if setup.startswith(("SWEEP_", "LEVEL_")):
        return setup.split("_", 1)[1]
    return "M5"


def chart_timeframe(period: str | None) -> str:
    """The timeframe the MT5 chart is on, from the EA's report (PERIOD_M5 becomes M5). Anything else is M15."""
    if not period:
        return "M15"
    tf = period.replace("PERIOD_", "").strip().upper()
    return tf if tf in CHART_TIMEFRAMES else "M15"


def chart_levels_for(candles: list[Candle]) -> dict:
    """Red, yellow and green lines for the timeframe the chart is on: latest swing high, the midpoint,
    and latest swing low. Uses the same definition as the M15 zone, so the lines match the rule."""
    swings = swing_points(candles)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    if not highs or not lows:
        return {}
    high, low = highs[-1].price, lows[-1].price
    return {"swing_high": high, "equilibrium": (high + low) / 2, "swing_low": low}


def _label(setup: str) -> str:
    if setup.startswith("SWEEP_"):
        return f"Sweep on {setup[6:]}"
    if setup.startswith("LEVEL_"):
        return f"Level reaction on {setup[6:]}"
    if setup == "BREAKOUT_RETEST":
        return "Breakout retest"
    return "Pullback"


def _scalp_rule(series: dict[str, list[Candle]], min_reward_risk: float = 1.5,
                sweep_lookback: int = SWEEP_LOOKBACK, forced_bias: str | None = None) -> dict:
    """Evaluate the scalp rule. `series` maps "H1", "M15", "M5", "M1" to closed candles."""
    for tf in TF_ORDER:
        if not series.get(tf):
            return _result(False, f"No {tf} candles", [])
    reads = {tf: read_timeframe(series[tf]) for tf in TF_ORDER}
    h1_dir, bias, m5_dir, m1_dir = [TREND_TO_DIRECTION.get(reads[t]["trend"]) for t in ("H1", "M15", "M5", "M1")]

    conds: list[dict] = []
    if bias is None and forced_bias is None:
        # M15 is ranging. Range edges are still trades: try a buy from the green edge and a sell from the red edge.
        for side in ("BUY", "SELL"):
            edge = _scalp_rule(series, min_reward_risk, sweep_lookback, forced_bias=side)
            if edge.get("valid"):
                return edge
        return _result(False, "M15 is sideways: no edge reaction at red or green is ready yet", conds)
    if bias is None:
        bias = forced_bias
    h1_ok = h1_dir in (None, bias)
    conds.append(_cond("Higher timeframe not against M15", h1_ok,
                       f"H1 {reads['H1']['trend']}, M15 {reads['M15']['trend']}"))
    if not h1_ok:
        return _result(False, "H1 trend opposes the M15 direction", conds)

    m15, m5, m1 = series["M15"], series["M5"], series["M1"]
    regime = m15_regime(m15)
    trending = regime["kind"] != "SIDEWAYS" and forced_bias is None   # a range edge trades only the edge
    sweep = _find_sweep(m15, bias, "M15", sweep_lookback) or _find_sweep(m5, bias, "M5", sweep_lookback)
    entry = stop = setup = None
    shift_word = "up" if bias == "BUY" else "down"
    if sweep is not None:
        confirm_tf = _confirmation(series, reads, bias, sweep["time"])
        if confirm_tf is not None:
            entry = series[confirm_tf][-1].close
            stop = sweep["extreme"]
            setup = f"SWEEP_{sweep['tf']}"
            conds.append(_cond("Entry trigger", True,
                               f"Liquidity trap: swept {sweep['level']:.5f} on {sweep['tf']}, "
                               f"{confirm_tf} structure shifted {shift_word}"))
    if setup is None and trending:
        pb = pullback_setup(m5, bias)
        if pb is not None:
            entry = m5[-1].close
            stop = pb["stop"]
            setup = "PULLBACK"
            conds.append(_cond("Entry trigger", True, f"5-minute pullback: {pb['detail']}; {pb['resume']}"))
    if setup is None and trending:
        br = breakout_retest(m5, bias)
        if br is not None:
            entry = m5[-1].close
            stop = br["stop"]
            setup = "BREAKOUT_RETEST"
            conds.append(_cond("Entry trigger", True, f"Breakout retest: {br['detail']}; {br['resume']}"))
    if setup is None and trending:
        cont = continuation_setup(m5, bias)
        if cont is not None:
            entry = m5[-1].close
            stop = cont["stop"]
            setup = "CONTINUATION"
            conds.append(_cond("Entry trigger", True, f"Continuation: {cont['detail']}"))
    if setup is None:
        lvl = _level_reaction(series, reads, bias)
        # A level reaction only trades with the 5-minute trend. Against it, price is simply bouncing in a move that is ending.
        if lvl is not None and m5_dir not in (None, bias):
            lvl = None
        if lvl is not None:
            entry = series[lvl["confirm_tf"]][-1].close
            stop = lvl["extreme"]
            setup = f"LEVEL_{lvl['reaction_tf']}"
            kind_word = "support" if bias == "BUY" else "resistance"
            conds.append(_cond("Entry trigger", True,
                               f"Price reacted at {kind_word} {lvl['level']:.5f}; "
                               f"{lvl['confirm_tf']} structure shifted {shift_word}"))
    if setup is None:
        if sweep is not None:
            conds.append(_cond("Entry trigger", False,
                               f"Swept {sweep['level']:.5f} on {sweep['tf']}; waiting for M5 or M1 to shift {shift_word}"))
            return _result(False, "No structure shift after the sweep", conds)
        note = "" if trending else " M15 is sideways, so pullbacks and breakout retests are not traded; only range edges are."
        conds.append(_cond("Entry trigger", False,
                           "No sweep, 5-minute pullback, breakout retest or reaction at a support or resistance level yet."
                           + note))
        return _result(False, "No trigger yet: no sweep, pullback or level reaction", conds)

    # The stop goes a small buffer beyond the extreme, so ordinary noise does not take it out.
    m5_range = _avg_range(m5)
    buffer = STOP_BUFFER_RANGE * m5_range
    stop = stop - buffer if bias == "BUY" else stop + buffer

    # Premium/discount: the M15 break leg's equilibrium. Buys belong in discount, sells in premium.
    pd = zone_leg(m15)
    wanted = "DISCOUNT" if bias == "BUY" else "PREMIUM"
    in_zone = pd is not None and ((entry < pd["equilibrium"]) if bias == "BUY" else (entry > pd["equilibrium"]))
    if pd is None:
        pd_detail = "No break of structure to measure premium and discount"
    else:
        zone = "DISCOUNT" if entry < pd["equilibrium"] else "PREMIUM"
        pd_detail = (f"Price {entry:,.2f} in {zone} of the break leg (equilibrium {pd['equilibrium']:,.2f}); "
                     f"{bias} needs {wanted}")
    level_trade = setup.startswith("LEVEL_") or setup in NO_ZONE_SETUPS
    if not level_trade:
        conds.append(_cond("Premium/discount zone", in_zone, pd_detail))
        if not in_zone:
            return _result(False, f"Price is not in {wanted} for a {bias}", conds)

    target = pick_target(bias, entry, stop, m15, _merged_levels(series), min_reward_risk)
    risk = (entry - stop) if bias == "BUY" else (stop - entry)
    reward = 0.0 if target is None else ((target - entry) if bias == "BUY" else (entry - target))
    rr = round(reward / risk, 2) if risk > TOLERANCE and target is not None else None
    conds.append(_cond("Target at opposing liquidity", target is not None,
                       f"Target {target:.5f}" if target is not None else "No opposing liquidity on H1, M15 or M5"))
    conds.append(_cond(f"Reward:risk at least {min_reward_risk}", rr is not None and rr >= min_reward_risk,
                       f"Reward:risk {rr}" if rr is not None else "Not computable"))

    # Soft confluences: shown and counted, never blocking.
    band = TOUCH_RANGES * m5_range if m5_range > TOLERANCE else TOLERANCE
    wanted_kind = "low" if bias == "BUY" else "high"
    swing_prices = [x.price for x in swing_points(m15) + swing_points(m5) if x.kind == wanted_kind]
    confluences = [
        {"name": "H1 agrees", "met": h1_dir == bias},
        {"name": "M5 agrees", "met": m5_dir == bias},
        {"name": "M1 agrees", "met": m1_dir == bias},
        {"name": "In premium/discount zone", "met": in_zone},
        {"name": "Stop sits on a swing level", "met": any(abs(p - stop) <= band for p in swing_prices)},
        {"name": f"Reward:risk {SCORE_RR:g} or better", "met": rr is not None and rr >= SCORE_RR},
    ]
    score = sum(1 for c in confluences if c["met"])

    valid = all(c["met"] for c in conds)
    failed = next((c["name"] for c in conds if not c["met"]), None)
    reason = f"{_label(setup)} setup confirmed" if valid else f"Not met: {failed}"
    return _result(valid, reason, conds,
                   setup=setup, direction=bias, entry=round(entry, 5), stop=round(stop, 5),
                   target=round(target, 5) if target is not None else None, reward_risk=rr,
                   score=score, confluences=confluences)


def market_context(series: dict[str, list[Candle]]) -> dict:
    """Plain facts about the market right now, for the narration. Read-only."""
    ctx: dict = {"h1_trend": None, "m15_trend": None, "m15_last_low": None, "m15_last_high": None,
                 "m5_trend": None, "price": None, "m15_swings": 0}
    if series.get("M5"):
        ctx["m5_trend"] = read_timeframe(series["M5"])["trend"]
    if series.get("H1"):
        ctx["h1_trend"] = read_timeframe(series["H1"])["trend"]
    if series.get("M15"):
        r = read_timeframe(series["M15"])
        ctx.update({"m15_trend": r["trend"], "m15_last_low": r["last_low"], "m15_last_high": r["last_high"],
                    "m15_swings": len(swing_points(series["M15"]))})
    tf_reads: dict = {}
    for tf in ("M1", "M5", "M15", "H1"):
        if series.get(tf):
            r = read_timeframe(series[tf])
            tf_reads[tf] = {"trend": r["trend"], "last_high": r["last_high"], "last_low": r["last_low"]}
    ctx["tf_reads"] = tf_reads
    for tf in ("M1", "M5", "M15", "H1"):
        if series.get(tf):
            ctx["price"] = series[tf][-1].close
            break
    return ctx


def scalp_setup(series: dict[str, list[Candle]], min_reward_risk: float = 1.5, sweep_lookback: int = 8) -> dict:
    result = _scalp_rule(series, min_reward_risk, sweep_lookback)
    result["regime"] = m15_regime(series["M15"]) if series.get("M15") else None
    result["context"] = market_context(series)
    result["levels"] = chart_levels(series, result)
    return result


def chart_levels(series: dict[str, list[Candle]], result: dict) -> dict:
    """Price levels the chart should show: swing high/low, equilibrium, the sweep, entry, stop and target."""
    levels: dict[str, float] = {}
    m15 = series.get("M15") or []
    if m15:
        high, low = m15_swing_extremes(m15)
        if high is not None:
            levels["swing_high"] = high
        if low is not None:
            levels["swing_low"] = low
        pd = zone_leg(m15)
        if pd is not None:
            levels["equilibrium"] = pd["equilibrium"]
    # Only the three chart lines: red (swing high), yellow (equilibrium), green (swing low). No entry, stop or target lines.
    return levels


def m15_swing_extremes(m15: list[Candle]) -> tuple[float | None, float | None]:
    swings = swing_points(m15)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    return (highs[-1].price if highs else None, lows[-1].price if lows else None)


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


SCALP_VIEW = {
    "M1": "Scalp view: a trade here is price reaching a red, yellow or green line and rejecting back, confirmed by M1 structure.",
    "M5": "Scalp view: M5 pullbacks, breakout retests and continuations are read here, and the lines show where price reacts.",
    "M15": "Direction view: M15 sets the trade direction, and H1 must not oppose it.",
    "H1": "Higher view: H1 is the larger trend. M15 sets the direction, and M5 and M1 time the entry.",
}

STAGE_LABELS = {
    "IDLE": "IDLE", "NO_DATA": "NO DATA", "OBSERVE": "OBSERVING", "TRADING": "TRADE OPEN",
    "VALIDATE": "VALIDATING", "VERIFY": "VERIFYING", "READY": "SETUP READY",
}


def _narrate_base(result: dict | None, scanner_on: bool, mode: str, connected: bool = True,
                  focus: str = "M15") -> dict:
    """Plain-English account of what the agent sees and what it is waiting for.

    Built only from the rule's own conditions and the market facts it read. Nothing is predicted.
    """
    if not scanner_on:
        return {"stage": "IDLE", "label": STAGE_LABELS["IDLE"],
                "lines": ["Scanner is off. Press Run analysis to start watching the pair you selected."]}
    if not connected:
        return {"stage": "NO_DATA", "label": STAGE_LABELS["NO_DATA"],
                "lines": ["MT5 is disconnected, so there is no market data to read yet."]}
    if not result:
        return {"stage": "OBSERVE", "label": STAGE_LABELS["OBSERVE"],
                "lines": ["Scanner is starting. The first market read arrives in a few seconds."]}

    ctx = result.get("context", {})
    conds = {c["name"]: c for c in result.get("conditions", [])}
    lines: list[str] = []
    h1, m15, m5 = ctx.get("h1_trend"), ctx.get("m15_trend"), ctx.get("m5_trend")
    tf_read = (ctx.get("tf_reads") or {}).get(focus, {})
    lines.append(f"Drawn on the {focus} chart. {focus} structure is {tf_read.get('trend') or 'n/a'}; last swing high "
                 f"{_fmt(tf_read.get('last_high'))}, last swing low {_fmt(tf_read.get('last_low'))}.")
    lines.append(SCALP_VIEW.get(focus, ""))
    regime = result.get("regime") or {}
    if regime.get("kind") in ("TREND", "SIDEWAYS"):
        lines.append(f"M15 is {regime['kind'].lower()} (efficiency {regime.get('efficiency')}). "
                     + ("Pullbacks and breakout retests are read." if regime["kind"] == "TREND"
                        else "Pullbacks and breakout retests are not traded; only range edges are."))
    lines.append(f"5-minute structure: {m5 or 'n/a'}.")
    lines.append(f"Reading H1 ({h1 or 'n/a'}) and M15 ({m15 or 'n/a'}) structure. Price {_fmt(ctx.get('price'))}.")

    higher = conds.get("Higher timeframe not against M15")
    if higher and not higher["met"]:
        lines.append("H1 is trending against M15. I only trade with the higher timeframe, so I am waiting.")
        return {"stage": "OBSERVE", "label": STAGE_LABELS["OBSERVE"], "lines": lines}

    bias = result.get("direction")
    if bias is None:
        lines.append("M15 is sideways. I am watching the green and red edges for a reaction, which can be traded "
                     "either way." if (result.get("regime") or {}).get("kind") == "SIDEWAYS"
                     else "M15 is ranging, so there is no direction yet. Waiting for M15 to start trending.")
        return {"stage": "OBSERVE", "label": STAGE_LABELS["OBSERVE"], "lines": lines}

    lv = result.get("levels", {})
    price_now = ctx.get("price")
    if price_now is not None and lv.get("swing_high") is not None and bias == "BUY" and price_now > lv["swing_high"]:
        lines.append(f"Price is above red {_fmt(lv['swing_high'])}, so red now acts as support.")
    if price_now is not None and lv.get("swing_low") is not None and bias == "SELL" and price_now < lv["swing_low"]:
        lines.append(f"Price is below green {_fmt(lv['swing_low'])}, so green now acts as resistance.")
    lines.append(f"Lines: red resistance {_fmt(lv.get('swing_high'))}, yellow equilibrium {_fmt(lv.get('equilibrium'))}, "
                 f"green support {_fmt(lv.get('swing_low'))}. "
                 + ("With the trend up I buy from green support or discount under yellow, aiming at red."
                    if bias == "BUY" else
                    "With the trend down I sell from red resistance or premium above yellow, aiming at green."))
    if price_now is not None and lv:
        parts = []
        for name, key in (("red", "swing_high"), ("yellow", "equilibrium"), ("green", "swing_low")):
            if lv.get(key) is not None:
                gap = lv[key] - price_now
                parts.append(f"{name} {_fmt(lv[key])} is {abs(gap):,.2f} {'above' if gap > 0 else 'below'} price")
        lines.append("From price: " + "; ".join(parts) + ".")
    level = ctx.get("m15_last_low") if bias == "BUY" else ctx.get("m15_last_high")
    side_word = "low" if bias == "BUY" else "high"
    lines.append(f"M15 leans {bias}. Watching the most recent M15 swing {side_word} at {_fmt(level)} for a "
                 f"liquidity trap, and the 5-minute for a pullback into the impulse.")

    trigger = conds.get("Entry trigger")
    if not trigger or not trigger["met"]:
        detail = trigger["detail"] if trigger else "no trigger yet"
        lines.append(f"No trigger yet: {detail}.")
        return {"stage": "VALIDATE", "label": STAGE_LABELS["VALIDATE"], "lines": lines}
    lines.append(f"Trigger found: {trigger['detail']}.")

    zone = conds.get("Premium/discount zone")
    if zone and not zone["met"]:
        wanted = "discount" if bias == "BUY" else "premium"
        lines.append(f"Waiting on the zone: {zone['detail']}. A {bias} wants price in {wanted}, so I wait for it.")
        return {"stage": "VALIDATE", "label": STAGE_LABELS["VALIDATE"], "lines": lines}
    if str(trigger["detail"]).startswith("Price reacted at"):
        lines.append("Level trade: the reaction at the line is the entry, so premium and discount do not gate it.")
    elif str(trigger["detail"]).startswith(("Continuation", "Breakout retest")):
        lines.append("Trade with the move: this trigger does not need premium or discount, so the zone does not gate it.")
    else:
        lines.append("Price is in the right zone. Checking the target and reward-to-risk.")
    if not result.get("valid"):
        lines.append(f"Not ready: {result.get('reason', '')}.")
        return {"stage": "VERIFY", "label": STAGE_LABELS["VERIFY"], "lines": lines}

    confirmed = ", ".join(c["name"] for c in result.get("confluences", []) if c["met"]) or "none"
    lines.append(f"Ready: {result['direction']} entry {_fmt(result['entry'])}, stop {_fmt(result['stop'])}, "
                 f"target {_fmt(result['target'])}, reward-to-risk {result['reward_risk']}. "
                 f"Confluence {result.get('score', 0)}/5 ({confirmed}). "
                 + ("Demo trade placed automatically." if mode == "PAPER"
                    else "Live mode: waiting for your click on the ticket."))
    return {"stage": "READY", "label": STAGE_LABELS["READY"], "lines": lines}


def narrate(result: dict | None, scanner_on: bool, mode: str, connected: bool = True,
            focus: str = "M15", trade_open: bool = False) -> dict:
    """What the agent sees, in words that match the chart's timeframe. A trade that is open overrides
    the watching stages, so the screen never says observing while a trade is running."""
    view = _narrate_base(result, scanner_on, mode, connected, focus)
    if trade_open and scanner_on and connected:
        view = {"stage": "TRADING", "label": STAGE_LABELS["TRADING"],
                "lines": ["A GoldSniperZ trade is open. Its stop moves as price goes into profit."] + view["lines"]}
    return view
