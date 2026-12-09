"""Scalp rule: liquidity trap on M15 aligned with H1 and M15, confirmed on M5 or M1."""
from goldsniperz.scalp import scalp_setup
from goldsniperz.smc import read_timeframe
from goldsniperz.strategy import Candle

T0 = 1_700_000_000


def bars_from(closes, step, wick=0.2):
    return [Candle(T0 + i * step, c, c + wick, c - wick, c) for i, c in enumerate(closes)]


def up_cycles(n, start=100.0, step=3.0):
    """Repeating rise-and-fall cycles: each cycle makes a higher swing high and a higher swing low."""
    out = []
    for k in range(n):
        b = start + step * k
        out += [b, b + 2, b + 4, b + 3.5]
    return out


def down_cycles(n, start=200.0, step=3.0):
    out = []
    for k in range(n):
        b = start - step * k
        out += [b, b - 2, b - 4, b - 3.5]
    return out


def with_break_up(base, step):
    """Append a bar that closes above the last lower high, which is a bullish market structure shift."""
    level = read_timeframe(bars_from(base, step))["last_high"]
    return bars_from(base + [level - 0.5, level + 1.0], step)


def bullish_scenario(m5=None, m1=None):
    """H1 and M15 rising. M15 sweeps the last swing low and closes back above it. M5 and M1 break up."""
    h1 = bars_from(up_cycles(12), 3600)
    base = up_cycles(12)
    low = read_timeframe(bars_from(base, 900))["last_low"]
    sweep_bar = Candle(T0 + len(base) * 900, low + 0.6, low + 0.8, low - 1.0, low + 0.5)
    m15 = bars_from(base, 900) + [sweep_bar]
    if m5 is None:
        m5 = with_break_up(down_cycles(40, start=133.6, step=0.01), 300)
    if m1 is None:
        m1 = with_break_up(down_cycles(200, start=133.6, step=0.01), 60)
    return {"H1": h1, "M15": m15, "M5": m5, "M1": m1}


def test_full_bullish_scalp_is_confirmed():
    res = scalp_setup(bullish_scenario(), min_reward_risk=1.0)
    assert res["valid"], res["reason"]
    assert res["direction"] == "BUY"
    assert res["stop"] < res["entry"] < res["target"]
    assert all(c["met"] for c in res["conditions"])


def test_setup_is_rejected_when_reward_risk_is_too_low():
    res = scalp_setup(bullish_scenario())  # default minimum is 1.5, the scenario gives about 1.07
    assert not res["valid"]
    assert res["reason"] == "Not met: Reward:risk at least 1.5"


def test_no_setup_when_h1_and_m15_disagree():
    scenario = bullish_scenario()
    scenario["H1"] = bars_from(down_cycles(12), 3600)
    res = scalp_setup(scenario, min_reward_risk=1.0)
    assert not res["valid"]
    assert res["reason"] == "H1 and M15 do not agree on direction"


def test_no_setup_without_a_structure_shift_on_m5_or_m1():
    scenario = bullish_scenario(m5=bars_from(down_cycles(40, start=133.6, step=0.01), 300),
                                m1=bars_from(down_cycles(200, start=133.6, step=0.01), 60))
    res = scalp_setup(scenario, min_reward_risk=1.0)
    assert not res["valid"]
    assert res["reason"] == "No structure shift after the sweep"


def test_missing_candles_are_reported():
    res = scalp_setup({"H1": [], "M15": [], "M5": [], "M1": []})
    assert not res["valid"]
    assert res["reason"] == "No H1 candles"


def test_engine_scalp_scan_reports_without_placing_orders(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, adapter = make_engine(tmp_path)
    adapter.candle_map = bullish_scenario()
    result = engine.scalp("XAUUSD")
    assert result["ok"] is True
    # Default minimum reward-to-risk is 1.5, which this scenario does not reach, so it is reported, not traded.
    assert result["scalp"]["valid"] is False
    assert result["scalp"]["reason"] == "Not met: Reward:risk at least 1.5"
    engine.scalp("XAUUSD")
    assert adapter.send_calls == []  # the scan never sends an order


def test_engine_scalp_scan_refuses_when_disconnected(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path, connected=False)
    result = engine.scalp("XAUUSD")
    assert result["ok"] is False
    assert "disconnected" in result["reason"]


def _ready_scalp():
    return {"ok": True, "symbol": "XAUUSD", "scalp": {
        "valid": True, "direction": "BUY", "entry": 133.4, "stop": 131.8, "target": 135.0,
        "reward_risk": 1.0, "reason": "Scalp setup confirmed", "conditions": []}}


def test_scanner_is_off_by_default_and_never_scans(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    calls = []
    engine.scalp = lambda symbol: calls.append(symbol) or _ready_scalp()
    engine.scanner_tick()
    assert calls == []
    assert engine.scanner_status()["enabled"] is False
    assert engine.scanner_status()["auto_trade"] is False


def test_paper_auto_trade_places_each_setup_once(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.scanner_set(enabled=True)
    engine.scalp = lambda symbol: _ready_scalp()
    orders = []
    engine.execute = lambda req, key, deviation=10: orders.append((req.side, req.stop_loss, req.take_profit)) or {}
    engine.scanner_tick()
    engine.scanner_last = 0  # let the next scan run immediately
    engine.scanner_tick()  # same setup again
    assert orders == [("BUY", 131.8, 135.0)]


def test_live_mode_never_places_an_order_automatically(tmp_path):
    from tests.test_engine_gates import make_engine
    from goldsniperz import config as cfg
    engine, adapter = make_engine(tmp_path)
    engine.scanner_set(enabled=True)
    engine.mode = cfg.LIVE
    engine.scalp = lambda symbol: _ready_scalp()
    engine.scanner_tick()
    assert adapter.send_calls == []
