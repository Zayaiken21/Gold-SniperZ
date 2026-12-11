"""Stop management for open GoldSniperZ trades. Pure logic: it returns the stop it would set.
A stop is never loosened, and it always stays on the losing side of price.

Stages: 0 holds the initial stop. At LOCK_AT_R of profit the stop moves to entry plus LOCK_FRACTION R,
keeping some profit while leaving room for a pullback. After PUSHES_NEEDED pushes (M5 swings reaching
PUSH_R in R from entry) and TRAIL_AT_R of profit, the stop trails the latest M5 swing, so a normal pullback
does not take the trade out before it continues."""
from .scalp import STOP_BUFFER_RANGE, TOLERANCE, _avg_range
from .strategy import swing_points

LOCK_AT_R = 1.0
LOCK_FRACTION = 0.25
TRAIL_AT_R = 2.0
PUSH_R = 1.0
PUSHES_NEEDED = 2
PUSH_WINDOW = 60


def _pushes(side: str, entry: float, risk: float, m5: list) -> int:
    sign = 1 if side == "BUY" else -1
    wanted = "high" if side == "BUY" else "low"
    recent = m5[-PUSH_WINDOW:]
    return sum(1 for s in swing_points(recent) if s.kind == wanted and sign * (s.price - entry) >= PUSH_R * risk)


def plan_stop(side: str, entry: float, initial_stop: float, current_stop: float, price: float, m5: list) -> dict:
    risk = abs(entry - initial_stop)
    if side not in ("BUY", "SELL") or risk <= TOLERANCE:
        return {"stop": current_stop, "current": current_stop, "changed": False, "stage": 0,
                "r": 0.0, "pushes": 0, "note": "no risk reference for this trade"}
    sign = 1 if side == "BUY" else -1
    r = sign * (price - entry) / risk
    pushes = _pushes(side, entry, risk, m5) if m5 else 0
    candidate, stage, note = current_stop, 0, "holding the initial stop"
    if r >= LOCK_AT_R:
        candidate = entry + sign * LOCK_FRACTION * risk
        stage, note = 1, f"in profit {r:.1f}R, locking {LOCK_FRACTION}R"
    if r >= TRAIL_AT_R and pushes >= PUSHES_NEEDED and m5:
        kind = "low" if side == "BUY" else "high"
        pivots = [s for s in swing_points(m5) if s.kind == kind]
        if pivots:
            trail = pivots[-1].price - sign * STOP_BUFFER_RANGE * _avg_range(m5)
            if sign * (price - trail) > 0 and sign * (trail - candidate) > 0:
                candidate, stage = trail, 2
                note = f"{pushes} pushes, trailing the latest swing at {pivots[-1].price:.5f}"
    new = candidate if sign * (candidate - current_stop) > 0 else current_stop
    if sign * (price - new) <= 0:
        new = current_stop
    return {"stop": round(new, 5), "current": round(current_stop, 5),
            "changed": abs(new - current_stop) > TOLERANCE, "stage": stage,
            "r": round(r, 2), "pushes": pushes, "note": note}
