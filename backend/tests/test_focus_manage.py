"""Timeframe focus, the stale-chart watchdog, stop management and the regime and breakout-retest rules."""
from goldsniperz.manage import plan_stop
from goldsniperz.scalp import breakout_retest, chart_levels_for, chart_timeframe, focus_timeframe, m15_regime
from goldsniperz.strategy import Candle


def _bars(closes, spread=0.1):
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        out.append(Candle(1_700_000_000 + i * 300, prev, c + spread, c - spread, c))
        prev = c
    return out


def test_focus_timeframe_follows_the_setup():
    assert focus_timeframe("SWEEP_M5") == "M5"
    assert focus_timeframe("LEVEL_M1") == "M1"
    assert focus_timeframe("PULLBACK") == "M5"
    assert focus_timeframe("BREAKOUT_RETEST") == "M5"
    assert focus_timeframe(None) == "M15"


def test_chart_timeframe_reads_the_ea_report():
    assert chart_timeframe("PERIOD_M5") == "M5"
    assert chart_timeframe("PERIOD_H1") == "H1"
    assert chart_timeframe("PERIOD_D1") == "M15"   # unsupported periods fall back to M15
    assert chart_timeframe(None) == "M15"


def test_sideways_m15_is_detected_and_a_trend_is_not():
    chop = _bars([100 + (0.2 if i % 2 else 0) for i in range(20)])
    trend = _bars([100 + 0.5 * i for i in range(20)])
    assert m15_regime(chop)["kind"] == "SIDEWAYS"
    assert m15_regime(trend)["kind"] == "TREND"


def test_chart_levels_for_match_the_swing_high_low_midpoint():
    candles = _bars([100, 101, 102, 103, 104, 103, 102, 101, 100, 101, 102, 103, 104, 105, 104, 103, 102, 101, 100])
    levels = chart_levels_for(candles)
    assert levels and levels["equilibrium"] == (levels["swing_high"] + levels["swing_low"]) / 2


def test_stop_locks_profit_at_one_r_and_never_loosens():
    plan = plan_stop("BUY", entry=100.0, initial_stop=99.0, current_stop=99.0, price=101.2, m5=[])
    assert plan["changed"] and plan["stop"] == 100.25 and plan["stage"] == 1
    kept = plan_stop("BUY", entry=100.0, initial_stop=99.0, current_stop=100.5, price=101.0, m5=[])
    assert kept["stop"] == 100.5 and not kept["changed"]


def test_stop_holds_initial_below_one_r():
    plan = plan_stop("SELL", entry=100.0, initial_stop=101.0, current_stop=101.0, price=99.6, m5=[])
    assert not plan["changed"] and plan["stage"] == 0


def test_breakout_retest_fires_after_a_strong_break_a_return_and_a_resumption():
    # Swing high at 104 is broken hard, price returns to touch it, then M5 closes back above the push high.
    m5 = _bars([100, 101, 102, 104, 102, 101, 101.5, 105.5, 106.5, 105.0, 104.3, 104.8, 105.5, 106.8,
                107.5, 107.0, 106.0, 107.2, 108.4, 108.6])
    result = breakout_retest(m5, "BUY")
    assert result is not None and result["stop"] <= result["level"]
    assert breakout_retest(m5, "SELL") is None
    assert breakout_retest(_bars([100 + 0.3 * i for i in range(20)]), "BUY") is None  # no break, no retest


def test_breakout_retest_ignores_a_short_series():
    assert breakout_retest(_bars([100.0] * 5), "BUY") is None


def test_watchdog_switches_the_chart_back_to_the_focus_timeframe(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.chart_markup = True
    engine.scanner_symbol = "XAUUSD"
    engine.chart_focus_tf = "M1"
    engine.chart.status_path.parent.mkdir(parents=True, exist_ok=True)
    engine.chart.status_path.write_text("chart_symbol=XAUUSD\nchart_period=PERIOD_M15\n", encoding="utf-8")
    engine.chart_watchdog()
    assert engine.chart_cmd_tf == "M1"


def test_watchdog_reports_a_silent_chart_without_crashing(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    engine.chart_markup = True
    engine.scanner_symbol = "XAUUSD"
    engine.chart_watchdog()   # the EA has never reported: must not raise
    assert engine.chart_cmd_tf is None


def test_chart_focus_follows_a_level_setup_to_its_timeframe(tmp_path):
    from tests.test_engine_gates import make_engine
    engine, _ = make_engine(tmp_path)
    assert engine._chart_focus("XAUUSD", {"setup": "LEVEL_M1"}) == "M1"
    assert engine.chart_cmd_tf == "M1"


def _flat_then(closes):
    return _bars([100.0] * 12 + closes)


def test_narration_words_differ_per_timeframe_and_never_quote_a_fixed_retracement():
    from goldsniperz.scalp import narrate
    ctx = {"h1_trend": "UP", "m15_trend": "UP", "m5_trend": "DOWN", "price": 101.0,
           "m15_last_low": 99.0, "m15_last_high": 103.0,
           "tf_reads": {"M1": {"trend": "DOWN", "last_high": 101.5, "last_low": 100.2},
                        "M5": {"trend": "DOWN", "last_high": 102.0, "last_low": 100.0},
                        "M15": {"trend": "UP", "last_high": 103.0, "last_low": 99.0},
                        "H1": {"trend": "UP", "last_high": 104.0, "last_low": 98.0}}}
    result = {"context": ctx, "conditions": [], "direction": None, "levels": {}}
    m1 = narrate(result, True, "PAPER", True, focus="M1")
    m5 = narrate(result, True, "PAPER", True, focus="M5")
    assert m1["lines"][0].startswith("Drawn on the M1 chart")
    assert m5["lines"][0].startswith("Drawn on the M5 chart")
    assert m1["lines"][1] != m5["lines"][1]
    assert all("38%" not in line and "79%" not in line for line in m1["lines"] + m5["lines"])


def test_an_open_trade_is_never_shown_as_observing():
    from goldsniperz.scalp import narrate
    result = {"context": {"tf_reads": {}}, "conditions": [], "direction": None, "levels": {}}
    view = narrate(result, True, "PAPER", True, focus="M5", trade_open=True)
    assert view["stage"] == "TRADING" and view["label"] == "TRADE OPEN"


def test_continuation_trades_a_move_that_already_started():
    from goldsniperz.scalp import continuation_setup
    m5 = _flat_then([101.0, 102.5, 103.5, 104.2, 103.2, 104.0, 105.0, 105.8, 106.5, 107.0, 106.4, 107.4])
    result = continuation_setup(m5, "BUY")
    assert result is not None and result["stop"] < m5[-1].close


def test_continuation_does_not_fire_when_price_has_lost_the_break():
    from goldsniperz.scalp import continuation_setup
    m5 = _flat_then([101.0, 102.5, 103.5, 104.2, 103.2, 102.0, 101.0, 100.5, 100.2, 100.1, 100.0, 99.9])
    assert continuation_setup(m5, "BUY") is None


def test_engine_reports_each_drawing_in_the_activity_feed(tmp_path):
    from tests.fakes import long_setup_candles
    from tests.test_engine_gates import make_engine
    engine, adapter = make_engine(tmp_path)
    base = long_setup_candles()
    adapter.candle_map = {"M1": base["M15"], "M5": base["M15"], "M15": base["M15"], "H1": base["H4"]}
    engine.chart_markup = True
    engine.scanner_symbol = "XAUUSD"
    engine.scalp("XAUUSD", quiet=True)
    messages = [e["message"] for e in engine.events_since(0)]
    assert any(m.startswith("Drawing on the") for m in messages), messages


def test_sideways_m15_still_trades_range_edges_and_never_crashes():
    from goldsniperz.scalp import scalp_setup
    chop = _bars([100.0 + (0.4 if i % 2 else 0.0) for i in range(120)])
    series = {"M1": chop, "M5": chop, "M15": chop, "H1": chop}
    result = scalp_setup(series)
    assert "valid" in result and "conditions" in result
    edge = scalp_setup({**series}, min_reward_risk=1.0)
    assert isinstance(edge, dict)


def test_spike_detector_flags_a_large_last_bar_only():
    from goldsniperz import engine as eng
    flat = _bars([100.0 + (i % 2) * 0.1 for i in range(25)])
    assert eng._is_spike(flat) is False
    big = flat[:-1] + [type(flat[-1])(flat[-1].time, 100.0, 110.0, 99.0, 109.0)]
    assert eng._is_spike(big) is True


def test_forex_hours_open_sunday_evening_and_close_friday_evening():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    from goldsniperz.engine import forex_open
    ny = ZoneInfo("America/New_York")
    assert forex_open(datetime(2026, 12, 13, 20, 44, tzinfo=ny)) is True   # Sunday evening
    assert forex_open(datetime(2026, 12, 13, 12, 0, tzinfo=ny)) is False   # Sunday before 5 PM
    assert forex_open(datetime(2026, 12, 12, 10, 0, tzinfo=ny)) is False   # Saturday
