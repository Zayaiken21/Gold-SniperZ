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
    assert res["reason"] == "H1 trend opposes the M15 direction"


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
    engine.scalp = lambda symbol, quiet=False: calls.append(symbol) or _ready_scalp()
    engine.scanner_tick()
    assert calls == []
    assert engine.scanner_status()["enabled"] is False
    assert engine.scanner_status()["auto_trade"] is False


def test_paper_auto_trade_places_each_setup_once(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.scanner_set(enabled=True)
    engine.scalp = lambda symbol, quiet=False: _ready_scalp()
    engine.preview = lambda req, deviation=10: {"summary": {"can_execute": True, "failed": []}}
    orders = []
    engine.execute = lambda req, key, deviation=10: orders.append((req.side, req.stop_loss, req.take_profit)) or {}
    engine.scanner_tick()
    engine.scanner_last = 0  # let the next scan run immediately
    engine.scanner_tick()  # same setup again
    assert orders == [("BUY", 131.8, 135.0)]


def test_setup_blocked_by_verification_is_not_traded_and_says_why(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.scanner_set(enabled=True)
    engine.scalp = lambda symbol, quiet=False: _ready_scalp()
    engine.preview = lambda req, deviation=10: {"summary": {"can_execute": False, "failed": [
        {"reason": "Spread 80 points exceeds limit 60"}]}}
    orders = []
    engine.execute = lambda req, key, deviation=10: orders.append(req) or {}
    engine.scanner_tick()
    assert orders == []
    assert "Spread 80 points" in engine.last_block


def test_live_mode_never_places_an_order_automatically(tmp_path):
    from tests.test_engine_gates import make_engine
    from goldsniperz import config as cfg
    engine, adapter = make_engine(tmp_path)
    engine.scanner_set(enabled=True)
    engine.mode = cfg.LIVE
    engine.scalp = lambda symbol, quiet=False: _ready_scalp()
    engine.scanner_tick()
    assert adapter.send_calls == []


def test_valid_scalp_setup_opens_a_paper_trade_through_the_checks(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, adapter = make_engine(tmp_path)  # clock is 10:00 UTC, inside the London session
    adapter.bid, adapter.ask = 133.3, 133.4  # the live quote sits at the scalp entry
    engine.scanner_set(enabled=True)
    ready = _ready_scalp()
    ready["scalp"]["target"], ready["scalp"]["reward_risk"] = 136.0, 1.63  # meets the 1.5 minimum
    engine.scalp = lambda symbol, quiet=False: ready
    engine.scanner_tick()
    assert engine.adapter.send_calls, "expected a demo order to be sent through the checks"


def test_narration_explains_the_wait_at_each_stage():
    from goldsniperz.scalp import narrate
    ctx = {"h1_trend": "UP", "m15_trend": "UP", "m15_last_low": 132.8, "m15_last_high": 137.2, "price": 134.0}
    observe = {"valid": False, "context": ctx, "direction": None,
               "conditions": [{"name": "Higher timeframe not against M15", "met": False, "detail": "H1 UP, M15 DOWN"}]}
    assert narrate(observe, True, "PAPER")["stage"] == "OBSERVE"

    validate = {"valid": False, "context": ctx, "direction": "BUY", "reason": "x",
                "conditions": [{"name": "Higher timeframe not against M15", "met": True, "detail": ""},
                               {"name": "Entry trigger", "met": False, "detail": "no sweep yet"}]}
    out = narrate(validate, True, "PAPER")
    assert out["stage"] == "VALIDATE"
    assert any("132.80" in line for line in out["lines"])  # names the level it is waiting on

    ready = {"valid": True, "context": ctx, "direction": "BUY", "entry": 133.4, "stop": 131.8,
             "target": 135.0, "reward_risk": 1.63, "reason": "ok",
             "conditions": [{"name": c, "met": True, "detail": ""} for c in (
                 "Higher timeframe not against M15", "Entry trigger",
                 "Target at opposing liquidity",
                 "Reward:risk at least 1.5")]}
    out = narrate(ready, True, "PAPER")
    assert out["stage"] == "READY" and "Demo trade placed automatically" in out["lines"][-1]
    assert "waiting for your click" in narrate(ready, True, "LIVE")["lines"][-1]


def test_scanner_switches_to_the_clicked_pair_and_selects_it_in_market_watch(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, adapter = make_engine(tmp_path)
    engine.scanner_set(True, "eurusd")
    assert engine.scanner_status()["symbol"] == "EURUSD"
    assert "EURUSD" in getattr(adapter, "selected", [])
    engine.scanner_set(True, "XAUUSD")
    assert engine.scanner_status()["symbol"] == "XAUUSD"


def test_chart_bridge_writes_key_value_commands_atomically(tmp_path):
    from goldsniperz.chart_bridge import ChartBridge
    bridge = ChartBridge(common_dir=tmp_path, login="5060106912")
    bridge.switch("EURUSD", "M15")
    text = bridge.path.read_text(encoding="utf-8")
    assert bridge.path.name == "goldsniperz_chart_5060106912.txt"
    assert "action=switch" in text and "symbol=EURUSD" in text and "timeframe=M15" in text
    assert not any(p.name.endswith(".tmp") for p in tmp_path.iterdir())


def test_markup_writes_levels_only_when_enabled(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.chart.common_dir = tmp_path
    engine.set_markup(True)
    assert engine.scanner_status()["markup"] is True
    engine.chart.markup("XAUUSD", {"entry": 134.41, "stop": 131.8}, True, text="Watching the sweep.")
    text = engine.chart.path.read_text(encoding="utf-8")
    assert "action=markup" in text and "level_entry=134.41000" in text and "text=Watching the sweep." in text
    engine.set_markup(False)
    assert "action=clear" in engine.chart.path.read_text(encoding="utf-8")


def test_switching_pairs_survives_a_market_watch_failure(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, adapter = make_engine(tmp_path)

    def boom(symbol):
        raise RuntimeError("terminal busy")
    adapter.select_symbol = boom
    result = engine.scanner_set(True, "eurusd")
    assert result["enabled"] is True
    assert engine.scanner_status()["symbol"] == "EURUSD"


def test_chart_write_replaces_an_existing_command_file(tmp_path):
    from goldsniperz.chart_bridge import ChartBridge
    bridge = ChartBridge(common_dir=tmp_path, login="1")
    bridge.switch("EURUSD")
    bridge.switch("GBPUSD")
    assert "symbol=GBPUSD" in bridge.path.read_text(encoding="utf-8")


def test_chart_status_reads_what_the_ea_reported(tmp_path):
    from goldsniperz.chart_bridge import ChartBridge
    bridge = ChartBridge(common_dir=tmp_path, login="9")
    assert bridge.read_status() is None
    bridge.status_path.write_text("chart_symbol=EURUSD\nresult=OK\n", encoding="utf-8")
    status = bridge.read_status()
    assert status["chart_symbol"] == "EURUSD" and status["result"] == "OK"


def test_ranging_h1_does_not_block_a_scalp():
    scenario = bullish_scenario()
    scenario["H1"] = bars_from([100.0 + (i % 2) * 0.1 for i in range(40)], 3600)
    res = scalp_setup(scenario, min_reward_risk=1.0)
    assert read_timeframe(scenario["H1"])["trend"] == "RANGE"
    assert res["valid"], res["reason"]
    assert res["conditions"][0]["name"] == "Higher timeframe not against M15"


def test_stop_sits_a_buffer_beyond_the_sweep():
    res = scalp_setup(bullish_scenario(), min_reward_risk=1.0)
    low_wick = res["stop"]
    sweep_low = bullish_scenario()["M15"][-1].low
    assert low_wick < sweep_low


def test_confluences_are_counted_but_never_block(monkeypatch):
    res = scalp_setup(bullish_scenario(), min_reward_risk=1.0)
    names = {c["name"] for c in res["confluences"]}
    assert {"H1 agrees", "M5 agrees", "M1 agrees"} <= names
    assert res["score"] == sum(1 for c in res["confluences"] if c["met"])


def test_pullback_needs_a_pullback_and_a_structure_shift_only(monkeypatch):
    from goldsniperz import scalp as scalp_mod
    m5 = bars_from(up_cycles(12, start=100, step=3), 300, wick=0.1)
    swings = scalp_mod.swing_points(m5)
    top = [x for x in swings if x.kind == "high"][-1]
    bottom = [x for x in swings if x.kind == "low" and x.index < top.index][-1]
    impulse = top.price - bottom.price
    half = top.price - 0.5 * impulse
    # Force a bullish structure shift so only the retrace band decides.
    monkeypatch.setattr(scalp_mod, "detect_mss",
                        lambda c, **k: {"direction": "BUY", "bar": len(c) - 1, "level": 0.0, "trend_before": "DOWN"})
    # Keep the impulse top as the last confirmed high: end the base at its cycle, then retrace to halfway,
    # then one bar that recovers a little so the low is confirmed and a structure shift can follow it.
    base = m5[:top.index + 2]
    t = m5[-1].time
    m5_half = base + [Candle(t, half, half + 0.1, half - 0.1, half),
                      Candle(t + 300, half + 0.2, half + 0.3, half + 0.1, half + 0.2)]
    pb = scalp_mod.pullback_setup(m5_half, "BUY")
    assert pb is not None and pb["stop"] < half
    m5_shallow = base + [Candle(t, top.price - 0.05 * impulse, top.price, top.price - 0.1 * impulse,
                                top.price - 0.05 * impulse),
                         Candle(t + 300, top.price - 0.04 * impulse, top.price, top.price - 0.06 * impulse,
                                top.price - 0.04 * impulse)]
    assert scalp_mod.pullback_setup(m5_shallow, "BUY") is not None   # no fixed retracement band any more


def test_test_trade_is_paper_only(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path, startup="ANALYSIS_ONLY")
    res = engine.test_trade()
    assert res["ok"] is False and "PAPER" in res["reason"]
    assert engine.close_paper_trades()["ok"] is False
