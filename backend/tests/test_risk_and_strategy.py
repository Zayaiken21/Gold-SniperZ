from datetime import datetime, timezone

import pytest

from goldsniperz.risk import RiskLimits, lot_on_step, reward_to_risk, side_levels_valid, size_position
from goldsniperz.strategy import Candle, detect_bos, detect_fvg, evaluate, session_flags, swing_points
from tests.fakes import GOLD, long_setup_candles


def ts(hour: int) -> int:
    return int(datetime(2026, 12, 9, hour, 0, tzinfo=timezone.utc).timestamp())


# ----------------------------------------------------------------- risk sizing
def test_lot_size_uses_broker_tick_specification():
    # 1% of 10,000 = 100 USD. Stop 5.00 away = 500 ticks of 1 USD per lot = 500 USD per lot -> 0.20 lots.
    s = size_position(10_000, 1.0, 2000.0, 1995.0, GOLD, "USD", RiskLimits())
    assert s.ok
    assert s.lot == pytest.approx(0.20)
    assert s.risk_money == pytest.approx(100.0)


def test_currency_mismatch_blocks_rather_than_guessing():
    s = size_position(10_000, 1.0, 2000.0, 1995.0, GOLD, "EUR", RiskLimits())
    assert not s.ok
    assert "conversion" in s.reason


def test_budget_below_broker_minimum_is_blocked():
    s = size_position(100, 0.5, 2000.0, 1995.0, GOLD, "USD", RiskLimits())
    assert not s.ok
    assert "minimum" in s.reason


def test_max_lot_cap_applies():
    limits = RiskLimits(max_lot=0.05)
    s = size_position(10_000, 1.0, 2000.0, 1995.0, GOLD, "USD", limits)
    assert s.ok and s.lot == pytest.approx(0.05)


def test_side_levels_and_reward_to_risk():
    assert side_levels_valid("BUY", 2000, 1995, 2010)[0]
    assert not side_levels_valid("BUY", 2000, 2005, 2010)[0]
    assert not side_levels_valid("SELL", 2000, 1995, 1990)[0]
    assert reward_to_risk(2000, 1995, 2010) == pytest.approx(2.0)


def test_lot_step_check():
    assert lot_on_step(0.2, GOLD)
    assert not lot_on_step(0.205, GOLD)


def test_limit_updates_are_validated():
    limits = RiskLimits()
    limits.update({"max_risk_per_trade_pct": 0.25})
    assert limits.max_risk_per_trade_pct == 0.25
    with pytest.raises(ValueError):
        limits.update({"max_risk_per_trade_pct": 50})
    with pytest.raises(ValueError):
        limits.update({"not_a_limit": 1})
    with pytest.raises(ValueError):
        limits.update({"allowed_sessions": ["MARS"]})


# ---------------------------------------------------------------- strategy
def test_session_windows_utc():
    assert session_flags(ts(2)) == {"ASIAN"}
    assert "LONDON" in session_flags(ts(10))
    assert "NEW_YORK" in session_flags(ts(15))


def test_swing_points_are_confirmed_fractals():
    candles = [Candle(i, 0, h, h - 1, h) for i, h in enumerate([5, 6, 9, 6, 5, 4, 5])]
    highs = [s for s in swing_points(candles) if s.kind == "high"]
    assert [s.index for s in highs] == [2]
    assert highs[0].price == 9


def test_bullish_fvg_detected():
    candles = [Candle(0, 0, 10, 9, 9.5), Candle(1, 9.5, 13, 9, 12.5), Candle(2, 12.5, 14, 12, 13.5)]
    fvg = detect_fvg(candles)
    assert fvg["direction"] == "BUY"
    assert fvg["bottom"] == 10 and fvg["top"] == 12


def test_bos_requires_close_beyond_prior_swing():
    # Swing high at index 2 (level 10); later closes move above 10.
    highs = [1, 2, 10, 3, 2, 3, 4, 5, 6, 7, 8, 9, 10.5, 10.8, 11]
    candles = [Candle(i, h - 0.5, h, h - 1, h - 0.2) for i, h in enumerate(highs)]
    bos = detect_bos(candles)
    assert bos is not None and bos["direction"] == "BUY"


def test_structure_condition_without_break_is_not_met():
    candles = {"M15": [Candle(i, 1, 2, 0.5, 1.5) for i in range(30)], "H4": [], "D1": []}
    sig = evaluate("XAUUSD", "M15", "H4", candles, frozenset({"MSS", "ORDER_BLOCK", "LIQUIDITY_SWEEP"}), ts(10))
    assert sig.valid is False
    assert [c.name for c in sig.conditions] == ["MSS", "ORDER_BLOCK", "LIQUIDITY_SWEEP"]
    assert all(c.met is False for c in sig.conditions)


def test_missing_data_is_not_reported_as_met():
    sig = evaluate("XAUUSD", "M15", "H4", {"M15": [], "H4": [], "D1": []},
                   frozenset({"BOS", "MTF_CONFIRMATION"}), ts(10))
    assert sig.valid is False
    assert all(c.met is not True for c in sig.conditions)


def test_complete_long_setup_is_valid():
    candles = long_setup_candles()
    sig = evaluate("XAUUSD", "M15", "H4", candles, frozenset({"MARKET_STRUCTURE", "BOS", "FVG",
                   "PREMIUM_DISCOUNT", "PREV_DAY_HL", "SESSION", "MTF_CONFIRMATION"}), ts(10))
    met = {c.name: c.met for c in sig.conditions}
    assert sig.direction == "BUY", [c.detail for c in sig.conditions]
    assert met == {"MARKET_STRUCTURE": True, "BOS": True, "FVG": True, "PREMIUM_DISCOUNT": True,
                   "PREV_DAY_HL": True, "SESSION": True, "MTF_CONFIRMATION": True}, met
    assert sig.valid is True
    assert sig.stop_reference is not None and sig.stop_reference < candles["M15"][-1].close


def test_long_setup_outside_discount_is_rejected():
    # Same structure, but the last close sits above the equilibrium of the break leg (premium).
    from tests.fakes import path_candles
    closes = [2000, 1990, 1980, 1990, 2000, 2010, 2000, 1995, 2003, 2011, 2019, 2025, 2020, 2015, 2012, 2012]
    candles = {"M15": path_candles(closes), "H4": path_candles(closes, step=14400), "D1": long_setup_candles()["D1"]}
    sig = evaluate("XAUUSD", "M15", "H4", candles, frozenset({"BOS", "PREMIUM_DISCOUNT"}), ts(10))
    pd = [c for c in sig.conditions if c.name == "PREMIUM_DISCOUNT"][0]
    assert pd.met is False
    assert sig.valid is False


def test_no_gap_at_1830_new_york_time():
    from datetime import datetime
    from zoneinfo import ZoneInfo
    # 18:30 New York in December (EST, UTC-5) is 23:30 UTC: the Asian session must be open.
    ts_est = int(datetime(2026, 12, 10, 18, 30, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert session_flags(ts_est) == {"ASIAN"}
    # 18:30 New York in July (EDT, UTC-4) is also Asian, because the sessions follow New York clock time.
    ts_edt = int(datetime(2026, 7, 10, 18, 30, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert session_flags(ts_edt) == {"ASIAN"}


def test_on_screen_time_is_new_york_time():
    from goldsniperz.nytime import ny_clock
    from datetime import datetime
    from zoneinfo import ZoneInfo
    ts = int(datetime(2026, 12, 10, 18, 5, 9, tzinfo=ZoneInfo("America/New_York")).timestamp())
    assert ny_clock(ts) == "18:05:09"


def test_risk_per_trade_is_set_separately_for_demo_and_live():
    from goldsniperz.risk import RiskLimits
    limits = RiskLimits()
    limits.update({"risk_live_pct": 1.0})
    assert limits.risk_for("LIVE") == 1.0
    assert limits.risk_for("PAPER") == 0.5
    limits.update({"risk_paper_pct": 2.0})
    assert limits.risk_for("PAPER") == 2.0
