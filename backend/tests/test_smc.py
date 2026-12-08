"""Structure detectors: sweeps, order blocks, market structure shifts and the multi-timeframe read."""
from goldsniperz.smc import detect_mss, detect_order_block, detect_sweep, liquidity_levels, read_timeframes
from goldsniperz.strategy import Candle


def bar(i, o, h, l, c):
    return Candle(time=1_700_000_000 + i * 60, open=o, high=h, low=l, close=c)


def from_closes(closes, wick=0.3):
    """Bars whose high and low sit just outside their own close, so each swing is a clean fractal."""
    return [bar(i, c, c + wick, c - wick, c) for i, c in enumerate(closes)]


def test_sweep_of_sell_side_liquidity_closing_back_above_is_bullish():
    candles = [bar(0, 101, 102, 100.5, 101), bar(1, 101, 101.5, 100.2, 100.8), bar(2, 100.8, 101, 99.5, 100.4)]
    levels = {"sell_side": [100.0], "buy_side": []}
    sweep = detect_sweep(candles, levels)
    assert sweep == {"direction": "BUY", "level": 100.0, "bar": 2, "side": "SELL_SIDE"}


def test_sweep_of_buy_side_liquidity_closing_back_below_is_bearish():
    candles = [bar(0, 99, 99.5, 98.8, 99.2), bar(1, 99.2, 100.6, 99.0, 99.4)]
    sweep = detect_sweep(candles, {"sell_side": [], "buy_side": [100.5]})
    assert sweep["direction"] == "SELL" and sweep["side"] == "BUY_SIDE"


def test_no_sweep_when_price_closes_through_the_level():
    candles = [bar(0, 101, 102, 99.5, 99.8)]  # wicked below 100 but closed below it too
    assert detect_sweep(candles, {"sell_side": [100.0], "buy_side": []}) is None


def test_liquidity_levels_include_extra_previous_day_levels():
    candles = from_closes([100, 102, 100, 98, 100, 102, 100])
    levels = liquidity_levels(candles, extra_lows=[97.0], extra_highs=[103.0])
    assert 97.0 in levels["sell_side"] and 103.0 in levels["buy_side"]


def test_bullish_order_block_is_last_down_candle_before_displacement():
    candles = [
        bar(0, 100, 101, 99, 100.5),
        bar(1, 100.5, 100.6, 99.5, 99.7),   # bearish candle: the order block
        bar(2, 99.7, 102.5, 99.6, 102.2),   # displacement closes above its high
        bar(3, 102.2, 103, 101.8, 102.8),
        bar(4, 102.8, 103.1, 100.2, 100.4),  # comes back into the zone
    ]
    ob = detect_order_block(candles, "BUY")
    assert ob["index"] == 1
    assert ob["zone_low"] == 99.5 and ob["zone_high"] == 100.6
    assert ob["in_zone"] is True


def test_order_block_is_ignored_once_mitigated():
    candles = [
        bar(0, 100, 101, 99, 100.5),
        bar(1, 100.5, 100.6, 99.5, 99.7),
        bar(2, 99.7, 102.5, 99.6, 102.2),
        bar(3, 102.2, 102.4, 98.9, 99.0),   # closes below the zone low: mitigated
    ]
    assert detect_order_block(candles, "BUY") is None


def test_bullish_mss_breaks_the_latest_lower_high_after_a_downtrend():
    # Lower high at 106 (after 110), lower low at 96 (after 100), then a close above 106.
    closes = [104, 108, 110, 104, 100, 103, 106, 102, 96, 100, 103, 107]
    candles = from_closes(closes, wick=0.2)
    mss = detect_mss(candles)
    assert mss is not None
    assert mss["direction"] == "BUY"
    assert mss["trend_before"] == "DOWN"


def test_no_mss_in_a_straight_trend():
    closes = [100, 101, 102, 103, 104, 105, 106, 107, 108, 109, 110, 111, 112]
    assert detect_mss(from_closes(closes)) is None


def test_read_timeframes_reports_neutral_without_agreement():
    flat = from_closes([100, 100.2, 99.8, 100.1, 99.9, 100.0] * 6)
    result = read_timeframes({"H1": flat, "M15": flat, "M5": flat, "M1": flat})
    assert result["bias"] == "NEUTRAL"
    assert set(result["timeframes"]) == {"H1", "M15", "M5", "M1"}
    for tf in result["timeframes"].values():
        assert {"trend", "mss", "sweep", "order_block_buy", "order_block_sell"} <= set(tf)
