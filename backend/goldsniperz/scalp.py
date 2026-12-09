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

from .smc import detect_sweep, liquidity_levels, read_timeframe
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


def scalp_setup(series: dict[str, list[Candle]], min_reward_risk: float = 1.5,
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
    conds.append(_cond("M15 liquidity trap at most recent swing", trap,
                       f"Swept {sweep['level']:.5f}" if sweep else "No recent sweep"))
    if not trap:
        return _result(False, "No liquidity trap on the most recent swing", conds)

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
    levels = liquidity_levels(m15)
    if bias == "BUY":
        target = min((p for p in levels["buy_side"] if p > entry), default=None)
        risk = entry - stop if stop is not None else 0.0
        reward = (target - entry) if target is not None else 0.0
    else:
        target = max((p for p in levels["sell_side"] if p < entry), default=None)
        risk = stop - entry if stop is not None else 0.0
        reward = (entry - target) if target is not None else 0.0

    conds.append(_cond("Target at opposing liquidity", target is not None,
                       f"Target {target:.5f}" if target is not None else "No opposing liquidity"))
    rr = round(reward / risk, 2) if risk > TOLERANCE and target is not None else None
    conds.append(_cond(f"Reward:risk at least {min_reward_risk}", rr is not None and rr >= min_reward_risk,
                       f"Reward:risk {rr}" if rr is not None else "Not computable"))
    valid = all(c["met"] for c in conds)
    failed = next((c["name"] for c in conds if not c["met"]), None)
    return _result(valid, "Scalp setup confirmed" if valid else f"Not met: {failed}", conds,
                   direction=bias, entry=round(entry, 5), stop=round(stop, 5) if stop else None,
                   target=round(target, 5) if target else None, reward_risk=rr)
