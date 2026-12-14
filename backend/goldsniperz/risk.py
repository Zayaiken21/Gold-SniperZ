"""Risk engine: configurable limits, position sizing and side/RR validation.

Pure functions only, so every rule can be unit-tested without a broker.
Lot size is derived from the broker's own tick specification for each symbol;
no instrument is assumed to share contract size or tick value with another.
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass, fields


@dataclass
class RiskLimits:
    max_risk_per_trade_pct: float = 0.5  # kept for older settings; the per-mode values below are used
    risk_paper_pct: float = 0.5          # risk per trade on the demo (PAPER) account
    risk_live_pct: float = 0.5           # risk per trade on the live account
    max_daily_loss_pct: float = 2.0
    max_drawdown_pct: float = 10.0
    max_open_positions: int = 3
    max_total_lots: float = 1.0
    max_lot: float = 0.5
    min_rr: float = 1.5
    max_spread_points: float = 60.0
    max_slippage_points: float = 20.0
    allowed_sessions: tuple = ("ASIAN", "LONDON", "NEW_YORK")
    min_margin_level_after_pct: float = 200.0

    _BOUNDS = {
        "max_risk_per_trade_pct": (0.01, 5.0),
        "risk_paper_pct": (0.01, 5.0),
        "risk_live_pct": (0.01, 5.0),
        "max_daily_loss_pct": (0.1, 20.0),
        "max_drawdown_pct": (0.5, 50.0),
        "max_open_positions": (1, 20),
        "max_total_lots": (0.01, 100.0),
        "max_lot": (0.01, 100.0),
        "min_rr": (0.5, 10.0),
        "max_spread_points": (1.0, 10_000.0),
        "max_slippage_points": (0.0, 1_000.0),
        "min_margin_level_after_pct": (100.0, 10_000.0),
    }
    _SESSIONS = ("ASIAN", "LONDON", "NEW_YORK")

    def risk_for(self, mode: str) -> float:
        """Risk per trade (percent of equity) for the given mode."""
        return self.risk_live_pct if mode == "LIVE" else self.risk_paper_pct

    def update(self, changes: dict) -> None:
        """Apply validated changes. Unknown keys and out-of-range values are rejected."""
        names = {f.name for f in fields(self) if not f.name.startswith("_")}
        for key, value in changes.items():
            if key not in names:
                raise ValueError(f"Unknown risk limit: {key}")
            if key == "allowed_sessions":
                sessions = tuple(value)
                bad = [s for s in sessions if s not in self._SESSIONS]
                if bad:
                    raise ValueError(f"Unknown session(s): {bad}")
                setattr(self, key, sessions)
                continue
            low, high = self._BOUNDS[key]
            number = int(value) if key == "max_open_positions" else float(value)
            if not (low <= number <= high):
                raise ValueError(f"{key} must be between {low} and {high}")
            setattr(self, key, number)

    def to_dict(self) -> dict:
        data = asdict(self)
        data["allowed_sessions"] = list(self.allowed_sessions)
        return data


@dataclass(frozen=True)
class SymbolSpec:
    """Broker contract specification, read from MT5 symbol_info at runtime."""

    name: str
    digits: int
    point: float
    tick_size: float
    tick_value: float          # value of one tick for one lot, in profit currency
    profit_currency: str
    contract_size: float
    volume_min: float
    volume_max: float
    volume_step: float
    stops_level_points: int


@dataclass(frozen=True)
class LotSizing:
    ok: bool
    lot: float
    risk_money: float
    loss_per_lot: float
    stop_distance: float
    reason: str


def _decimals(step: float) -> int:
    return max(0, -int(math.floor(math.log10(step))))


def size_position(
    equity: float,
    risk_pct: float,
    entry: float,
    stop: float,
    spec: SymbolSpec,
    account_currency: str,
    limits: RiskLimits,
) -> LotSizing:
    stop_distance = abs(entry - stop)
    if stop_distance <= 0:
        return LotSizing(False, 0.0, 0.0, 0.0, 0.0, "Stop distance is zero.")
    if spec.profit_currency != account_currency:
        return LotSizing(
            False, 0.0, 0.0, 0.0, stop_distance,
            f"Profit currency {spec.profit_currency} differs from account currency "
            f"{account_currency}. Currency conversion is not implemented, so the order is blocked.",
        )
    if spec.tick_size <= 0 or spec.tick_value <= 0:
        return LotSizing(False, 0.0, 0.0, 0.0, stop_distance, "Broker tick specification is missing.")
    if spec.volume_step <= 0:
        return LotSizing(False, 0.0, 0.0, 0.0, stop_distance, "Broker volume step is missing.")

    loss_per_lot = (stop_distance / spec.tick_size) * spec.tick_value
    risk_money = equity * risk_pct / 100.0
    raw_lot = risk_money / loss_per_lot
    cap = min(limits.max_lot, spec.volume_max)
    step = spec.volume_step
    lot = math.floor(min(raw_lot, cap) / step + 1e-9) * step
    lot = round(lot, _decimals(step))

    if lot < spec.volume_min:
        return LotSizing(
            False, 0.0, risk_money, loss_per_lot, stop_distance,
            f"Risk budget {risk_money:.2f} {account_currency} allows {raw_lot:.4f} lots, "
            f"below the broker minimum {spec.volume_min}.",
        )
    return LotSizing(True, lot, risk_money, loss_per_lot, stop_distance, "ok")


def side_levels_valid(side: str, entry: float, stop: float, target: float) -> tuple[bool, str]:
    if side == "BUY":
        if not (stop < entry < target):
            return False, "For a BUY, stop-loss must be below entry and take-profit above entry."
    elif side == "SELL":
        if not (target < entry < stop):
            return False, "For a SELL, stop-loss must be above entry and take-profit below entry."
    else:
        return False, f"Unknown side {side}."
    return True, "ok"


def reward_to_risk(entry: float, stop: float, target: float) -> float:
    risk = abs(entry - stop)
    if risk <= 0:
        return 0.0
    return abs(target - entry) / risk


def lot_on_step(lot: float, spec: SymbolSpec) -> bool:
    if spec.volume_step <= 0:
        return False
    units = lot / spec.volume_step
    return abs(units - round(units)) < 1e-6


def _limits_file(db_path: str):
    import pathlib
    return pathlib.Path(db_path).with_name("risk_limits.json")


def load_limits(db_path: str) -> RiskLimits:
    """Limits saved from the dashboard. A missing or unreadable file means the defaults."""
    import json
    limits = RiskLimits()
    path = _limits_file(db_path)
    if path.exists():
        try:
            limits.update(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            pass  # a bad file must never stop trading; defaults apply
    return limits


def save_limits(limits: RiskLimits, db_path: str) -> None:
    """Write the limits beside the database so a restart keeps them."""
    import json
    path = _limits_file(db_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(limits.to_dict(), indent=2), encoding="utf-8")
    tmp.replace(path)
