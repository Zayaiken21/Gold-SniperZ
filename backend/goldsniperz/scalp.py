"""Scalp setups: a liquidity trap on M15 aligned with H1 and M15 trend, confirmed on M5 or M1.

A BUY setup needs all of these, in order:
  1. H1 and M15 trends both UP (BUY) or both DOWN (SELL).
  2. M15 sweeps the most recent swing low (BUY) or swing high (SELL). That is the liquidity trap.
  3. M5 or M1 shows a market structure shift in the trade direction after the sweep.
  4. A target exists at the nearest opposing liquidity level.
  5. Reward-to-risk is at least `min_reward_risk`.

Pure functions over closed candles. The last candle of each series is treated as the latest
closed bar. Nothing here places an order.
"""
from __future__ import annotations

from .smc import detect_mss, detect_sweep, liquidity_levels, read_timeframe
from .strategy import detect_bos, premium_discount, swing_points
from .strategy import Candle

TOLERANCE = 1e-9
TREND_TO_DIRECTION = {"UP": "BUY", "DOWN": "SELL"}


def _cond(name: str, met: bool, detail: str) -> dict:
    return {"name": name, "met": met, "detail": detail}


def _result(valid: bool, reason: str, conditions: list[dict], **extra) -> dict:
    out = {"valid": valid, "reason": reason, "conditions": conditions, "direction": None,
           "entry": None, "stop": None, "target": None, "reward_risk": None}
    out.update(extra)
    return out


PULLBACK_MIN, PULLBACK_MAX = 0.382, 0.786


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
        detail = f"Retraced {retrace:.1%} of the M5 impulse {bottom.price:.5f} to {top.price:.5f}"
        resume = f"Structure shift up at bar {mss['bar']}" if resumed else "No M5 structure shift after the low"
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
        detail = f"Retraced {retrace:.1%} of the M5 impulse {top.price:.5f} to {bottom.price:.5f}"
        resume = f"Structure shift down at bar {mss['bar']}" if resumed else "No M5 structure shift after the high"
    if not (PULLBACK_MIN <= retrace <= PULLBACK_MAX) or not resumed:
        return None
    return {"stop": stop, "detail": detail, "resume": resume, "impulse": impulse}


def pick_target(direction: str, entry: float, stop: float, m15: list[Candle], levels: dict,
                min_reward_risk: float) -> float | None:
    """The nearest 15-minute target that still pays at least min_reward_risk: equilibrium of the
    impulse, or opposing liquidity. Closer targets are hit more often; the reward gate keeps them worth taking."""
    pd = premium_discount(m15, detect_bos(m15))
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


SR_TOLERANCE = 0.25   # a pullback extreme within 25% of the impulse size counts as touching a level


def continuation_setup(series: dict[str, list[Candle]], direction: str, min_reward_risk: float = 1.5) -> dict | None:
    """Continuation with the 15-minute trend: a 5-minute pullback that touches support (BUY) or
    resistance (SELL), then 5-minute structure resumes. Returns a full result, or None when no pullback fits."""
    m15, m5 = series["M15"], series["M5"]
    pb = pullback_setup(m5, direction)
    if pb is None:
        return None
    stop, impulse = pb["stop"], pb["impulse"]
    wanted_kind = "low" if direction == "BUY" else "high"
    levels = [x.price for x in swing_points(m15) + swing_points(m5) if x.kind == wanted_kind]
    touching = [p for p in levels if abs(p - stop) <= SR_TOLERANCE * impulse]
    label = "support" if direction == "BUY" else "resistance"

    entry = m5[-1].close
    target = pick_target(direction, entry, stop, m15, liquidity_levels(m15), min_reward_risk)
    if direction == "BUY":
        risk, reward = entry - stop, (target - entry) if target is not None else 0.0
    else:
        risk, reward = stop - entry, (entry - target) if target is not None else 0.0
    rr = round(reward / risk, 2) if risk > TOLERANCE and target is not None else None

    conds = [
        _cond(f"M15 trend {direction}", True, f"M15 trend points {direction}"),
        _cond("M5 pullback into the impulse", True, pb["detail"]),
        _cond("M5 structure resumes after the pullback", True, pb["resume"]),
        _cond(f"Pullback touches {label}", bool(touching),
              f"{label.title()} at {touching[0]:.5f} near the pullback {stop:.5f}" if touching
              else f"No {label} within reach of the pullback"),
        _cond("Target at opposing liquidity", target is not None,
              f"Target {target:.5f}" if target is not None else "No opposing liquidity"),
        _cond(f"Reward:risk at least {min_reward_risk}", rr is not None and rr >= min_reward_risk,
              f"Reward:risk {rr}" if rr is not None else "Not computable"),
    ]
    valid = all(c["met"] for c in conds)
    failed = next((c["name"] for c in conds if not c["met"]), None)
    return _result(valid, "Continuation setup confirmed" if valid else f"Not met: {failed}", conds,
                   setup="CONTINUATION", direction=direction, entry=round(entry, 5), stop=round(stop, 5),
                   target=round(target, 5) if target else None, reward_risk=rr)


def _scalp_rule(series: dict[str, list[Candle]], min_reward_risk: float = 1.5,
                sweep_lookback: int = 8) -> dict:
    """Evaluate the scalp rule. `series` maps "H1", "M15", "M5", "M1" to closed candles."""
    conds: list[dict] = []
    for tf in ("H1", "M15"):
        if not series.get(tf):
            return _result(False, f"No {tf} candles", conds)
    for tf in ("M5", "M1"):
        if not series.get(tf):
            return _result(False, f"No {tf} candles", conds)

    reads = {tf: read_timeframe(series[tf]) for tf in ("H1", "M15", "M5", "M1")}
    bias = TREND_TO_DIRECTION.get(reads["H1"]["trend"])
    m15_dir = TREND_TO_DIRECTION.get(reads["M15"]["trend"])

    aligned = bias is not None and m15_dir == bias
    conds.append(_cond("H1 and M15 aligned", aligned,
                       f"H1 {reads['H1']['trend']}, M15 {reads['M15']['trend']}"))
    if not aligned:
        # Continuation: the 15-minute trend alone sets the direction, and the 5-minute pullback
        # must land on a support or resistance level.
        if m15_dir is not None:
            cont = continuation_setup(series, m15_dir, min_reward_risk)
            if cont is not None and cont["valid"]:
                return cont
        return _result(False, "H1 and M15 do not agree on direction", conds)

    m15 = series["M15"]
    sweep = detect_sweep(m15, liquidity_levels(m15), lookback=sweep_lookback)
    if bias == "BUY":
        expected_level = reads["M15"]["last_low"]
        stop_source = m15[sweep["bar"]].low if sweep else None
    else:
        expected_level = reads["M15"]["last_high"]
        stop_source = m15[sweep["bar"]].high if sweep else None

    trap = (sweep is not None and sweep["direction"] == bias and expected_level is not None
            and abs(sweep["level"] - expected_level) <= TOLERANCE)
    if not trap:
        # No sweep: look for a 5-minute pullback continuation or retracement instead.
        pb = pullback_setup(series["M5"], bias)
        if pb is None:
            conds.append(_cond("M15 liquidity trap at most recent swing", False,
                               f"Swept {sweep['level']:.5f}" if sweep else "No recent sweep"))
            return _result(False, "No liquidity trap on the most recent swing", conds)
        conds.append(_cond("M5 pullback into the impulse", True, pb["detail"]))
        conds.append(_cond("M5 structure resumes after the pullback", True, pb["resume"]))
        entry = series["M5"][-1].close
        stop = pb["stop"]
        setup = "PULLBACK"
    else:
        conds.append(_cond("M15 liquidity trap at most recent swing", True, f"Swept {sweep['level']:.5f}"))
        sweep_time = m15[sweep["bar"]].time
        confirm_tf = None
        for tf in ("M5", "M1"):
            mss = reads[tf]["mss"]
            if mss and mss["direction"] == bias and series[tf][mss["bar"]].time > sweep_time:
                confirm_tf = tf
                break
        conds.append(_cond("M5 or M1 structure shift after the sweep", confirm_tf is not None,
                           f"Confirmed on {confirm_tf}" if confirm_tf else "No shift after the sweep"))
        if confirm_tf is None:
            return _result(False, "No structure shift after the sweep", conds)
        entry = series[confirm_tf][-1].close
        stop = stop_source
        setup = "SWEEP"

    # Premium/discount: the strategy's equilibrium of the M15 impulse leg. Buys belong in discount, sells in premium.
    pd = premium_discount(m15, detect_bos(m15))
    wanted = "DISCOUNT" if bias == "BUY" else "PREMIUM"
    in_zone = pd is not None and ((entry < pd["equilibrium"]) if bias == "BUY" else (entry > pd["equilibrium"]))
    if pd is None:
        pd_detail = "No break of structure to measure premium and discount"
    else:
        zone = "DISCOUNT" if entry < pd["equilibrium"] else "PREMIUM"
        pd_detail = (f"Price {entry:,.2f} in {zone} of the break leg (equilibrium {pd['equilibrium']:,.2f}); "
                     f"{bias} needs {wanted}")
    conds.append(_cond("Premium/discount zone", in_zone, pd_detail))
    if not in_zone:
        return _result(False, f"Price is not in {wanted} for a {bias}", conds)
    levels = liquidity_levels(m15)
    target = pick_target(bias, entry, stop, m15, levels, min_reward_risk)
    if bias == "BUY":
        risk = entry - stop if stop is not None else 0.0
        reward = (target - entry) if target is not None else 0.0
    else:
        risk = stop - entry if stop is not None else 0.0
        reward = (entry - target) if target is not None else 0.0

    conds.append(_cond("Target at opposing liquidity", target is not None,
                       f"Target {target:.5f}" if target is not None else "No opposing liquidity"))
    rr = round(reward / risk, 2) if risk > TOLERANCE and target is not None else None
    conds.append(_cond(f"Reward:risk at least {min_reward_risk}", rr is not None and rr >= min_reward_risk,
                       f"Reward:risk {rr}" if rr is not None else "Not computable"))
    valid = all(c["met"] for c in conds)
    failed = next((c["name"] for c in conds if not c["met"]), None)
    return _result(valid, f"{setup.title()} setup confirmed" if valid else f"Not met: {failed}", conds,
                   setup=setup, direction=bias, entry=round(entry, 5), stop=round(stop, 5) if stop else None,
                   target=round(target, 5) if target else None, reward_risk=rr)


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
    for tf in ("M1", "M5", "M15", "H1"):
        if series.get(tf):
            ctx["price"] = series[tf][-1].close
            break
    return ctx


def scalp_setup(series: dict[str, list[Candle]], min_reward_risk: float = 1.5, sweep_lookback: int = 8) -> dict:
    result = _scalp_rule(series, min_reward_risk, sweep_lookback)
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
        pd = premium_discount(m15, detect_bos(m15))
        if pd is not None:
            levels["equilibrium"] = pd["equilibrium"]
    for name in ("entry", "stop", "target"):
        if result.get(name) is not None:
            levels[name] = result[name]
    return levels


def m15_swing_extremes(m15: list[Candle]) -> tuple[float | None, float | None]:
    swings = swing_points(m15)
    highs = [s for s in swings if s.kind == "high"]
    lows = [s for s in swings if s.kind == "low"]
    return (highs[-1].price if highs else None, lows[-1].price if lows else None)


def _fmt(value) -> str:
    return "n/a" if value is None else f"{value:,.2f}"


STAGE_LABELS = {
    "IDLE": "IDLE", "NO_DATA": "NO DATA", "OBSERVE": "OBSERVING",
    "VALIDATE": "VALIDATING", "VERIFY": "VERIFYING", "READY": "SETUP READY",
}


def narrate(result: dict | None, scanner_on: bool, mode: str, connected: bool = True) -> dict:
    """Plain-English account of what the agent sees and what it is waiting for.

    Built only from the rule's own conditions and the market facts it read. Nothing is predicted.
    """
    if not scanner_on:
        return {"stage": "IDLE", "label": STAGE_LABELS["IDLE"],
                "lines": ["Scanner is off. Press Run analysis to start watching XAUUSD."]}
    if not connected:
        return {"stage": "NO_DATA", "label": STAGE_LABELS["NO_DATA"],
                "lines": ["MT5 is disconnected, so there is no market data to read yet."]}
    if not result:
        return {"stage": "OBSERVE", "label": STAGE_LABELS["OBSERVE"],
                "lines": ["Scanner is starting. The first market read arrives in a few seconds."]}

    ctx = result.get("context", {})
    conds = {c["name"]: c for c in result.get("conditions", [])}
    lines: list[str] = []
    h1, m15 = ctx.get("h1_trend"), ctx.get("m15_trend")
    m5 = ctx.get("m5_trend")
    lines.append(f"5-minute structure: {m5 or 'n/a'}. Pullbacks of 38% to 79% into it are the continuation entries.")
    lines.append(f"Reading H1 ({h1 or 'n/a'}) and M15 ({m15 or 'n/a'}) structure. "
                 f"Price {_fmt(ctx.get('price'))}.")

    aligned = conds.get("H1 and M15 aligned")
    if not aligned or not aligned["met"]:
        lines.append("Higher timeframes disagree. A scalp needs H1 and M15 pointing the same way, so I am waiting.")
        return {"stage": "OBSERVE", "label": STAGE_LABELS["OBSERVE"], "lines": lines}

    bias = result.get("direction") or ("BUY" if h1 == "UP" else "SELL")
    level = ctx.get("m15_last_low") if bias == "BUY" else ctx.get("m15_last_high")
    side_word = "low" if bias == "BUY" else "high"
    lines.append(f"H1 and M15 both lean {bias}. Watching the most recent M15 swing {side_word} at {_fmt(level)} "
                 f"for a liquidity trap.")

    trap = conds.get("M15 liquidity trap at most recent swing")
    if not trap or not trap["met"]:
        lines.append(f"No sweep yet. A {bias} setup needs price to wick through {_fmt(level)} and close back "
                     f"{'above' if bias == 'BUY' else 'below'} it.")
        return {"stage": "VALIDATE", "label": STAGE_LABELS["VALIDATE"], "lines": lines}

    lines.append(f"Liquidity trap confirmed: {trap['detail'].lower()}. Waiting for M5 or M1 to shift structure "
                 f"{'up' if bias == 'BUY' else 'down'} after the sweep.")
    confirm = conds.get("M5 or M1 structure shift after the sweep")
    if not confirm or not confirm["met"]:
        return {"stage": "VALIDATE", "label": STAGE_LABELS["VALIDATE"], "lines": lines}

    lines.append("Confirmation found on the lower timeframe.")
    zone = conds.get("Premium/discount zone")
    if zone and not zone["met"]:
        wanted = "discount" if bias == "BUY" else "premium"
        lines.append(f"Waiting on the zone: {zone['detail']}. A {bias} wants price in {wanted}, so I wait for it.")
        return {"stage": "VALIDATE", "label": STAGE_LABELS["VALIDATE"], "lines": lines}
    lines.append("Price is in the right zone. Checking the target and reward-to-risk.")
    if not result.get("valid"):
        lines.append(f"Not ready: {result.get('reason', '')}.")
        return {"stage": "VERIFY", "label": STAGE_LABELS["VERIFY"], "lines": lines}

    lines.append(f"Ready: {result['direction']} entry {_fmt(result['entry'])}, stop {_fmt(result['stop'])}, "
                 f"target {_fmt(result['target'])}, reward-to-risk {result['reward_risk']}. "
                 + ("Demo trade placed automatically." if mode == "PAPER"
                    else "Live mode: waiting for your click on the ticket."))
    return {"stage": "READY", "label": STAGE_LABELS["READY"], "lines": lines}
