"""Safety-gate tests. Every test here must pass before a change to execution logic ships."""
import time
from datetime import datetime, timezone

import pytest

from goldsniperz import config as cfg
from goldsniperz.audit import AuditLog
from goldsniperz.engine import Engine, TradeRequest, _stats
from goldsniperz.risk import RiskLimits
from goldsniperz.strategy import Condition, Signal
from goldsniperz.verification import FAILED, run_checks, CHECK_NAMES
from tests.fakes import FakeAdapter

WED_10_UTC = int(datetime(2026, 12, 9, 10, 0, tzinfo=timezone.utc).timestamp())
TOKEN = "t" * 32


def make_settings(tmp_path, startup="PAPER", allow_live=False, logins=()):
    return cfg.Settings(
        api_token=TOKEN, cors_origins=(), startup_mode=startup, allow_live_trading=allow_live,
        db_path=str(tmp_path / "t.sqlite3"), authorization_minutes_max=60,
        watchlist=("XAUUSD",), allowed_account_logins=tuple(logins), mt5_path=None, mt5_login=None,
        mt5_password=None, mt5_server=None, quote_max_age_seconds=10, signal_max_age_seconds=300,
    )


def make_engine(tmp_path, startup="PAPER", allow_live=False, connected=True, logins=()):
    settings = make_settings(tmp_path, startup, allow_live, logins)
    adapter = FakeAdapter(WED_10_UTC, connected=connected)
    audit = AuditLog(settings.db_path)
    engine = Engine(settings, adapter, audit, limits=RiskLimits(), clock=lambda: WED_10_UTC)
    return engine, adapter


def inject_valid_signal(engine, direction="BUY", generated_at=WED_10_UTC):
    engine.signals["XAUUSD"] = Signal(
        symbol="XAUUSD", timeframe="M15", direction=direction, generated_at=generated_at,
        conditions=[Condition("BOS", True, "test"), Condition("FVG", True, "test")],
    )


def buy_request(stop=1995.0, target=2010.0):
    return TradeRequest("XAUUSD", "BUY", stop, target, None)


# ------------------------------------------------------------------ modes
def test_analysis_only_never_places_orders(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY")
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-analysis-1", 10)
    assert result["status"] == "REJECTED"
    assert adapter.send_calls == []


def test_paper_open_sends_order_to_demo_account(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-paper-open-1", 10)
    assert result["status"] == "OPENED_CONFIRMED"
    assert result["mode"] == "PAPER"
    assert len(adapter.send_calls) == 1


def test_paper_open_refused_when_login_is_not_demo(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    adapter.demo = False
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-paper-nondemo-1", 10)
    assert result["status"] == "REJECTED"
    assert adapter.send_calls == []


def test_idempotency_key_replays_instead_of_duplicating(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    inject_valid_signal(engine)
    first = engine.execute(buy_request(), "key-replay-0001", 10)
    second = engine.execute(buy_request(), "key-replay-0001", 10)
    assert first["ticket"] == second["ticket"]
    assert second["replayed"] is True
    assert len(adapter.send_calls) == 1


def test_paper_close_closes_the_demo_position(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    inject_valid_signal(engine)
    opened = engine.execute(buy_request(), "key-paper-close-1", 10)
    closed = engine.close(opened["ticket"], None, "key-paper-close-2", 10)
    assert closed["status"] != "REJECTED"
    assert len(adapter.close_calls) == 1


def test_paper_mode_cannot_close_a_ticket_on_a_non_demo_login(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    adapter.demo = False
    adapter.open_positions.append({"ticket": 555, "symbol": "XAUUSD", "side": "BUY", "volume": 0.1,
                                   "price_open": 2000, "sl": 1995, "tp": 2010, "magic": 1, "time": 0})
    result = engine.close(555, None, "key-paper-broker-1", 10)
    assert result["status"] == "REJECTED"
    assert adapter.close_calls == []


# ------------------------------------------------------------- live gating
def test_live_refused_without_operator_flag(tmp_path):
    engine, _ = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=False)
    with pytest.raises(PermissionError):
        engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    with pytest.raises(PermissionError):
        engine.set_mode("LIVE")


def test_live_requires_exact_phrase_then_executes_when_confirmed(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    with pytest.raises(PermissionError):
        engine.authorize_live("i authorize", 5)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-live-open-1", 10)
    assert result["status"] == "OPENED_CONFIRMED"
    assert len(adapter.send_calls) == 1


def test_expired_live_authorization_downgrades_mode(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    engine.auth_expires = time.time() - 1
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-live-expired-1", 10)
    assert result["status"] == "REJECTED"
    assert engine.mode == "ANALYSIS_ONLY"
    assert adapter.send_calls == []


def test_emergency_stop_blocks_entries_and_revokes_live(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    engine.emergency_stop(True, "test")
    assert engine.mode == "ANALYSIS_ONLY"
    assert engine.live_authorized() is False
    inject_valid_signal(engine)
    assert engine.execute(buy_request(), "key-emergency-1", 10)["status"] == "REJECTED"
    with pytest.raises(PermissionError):
        engine.emergency_stop(False, confirmation="resume")
    engine.emergency_stop(False, confirmation="RESUME ENTRIES")
    assert engine.emergency is False


def test_unconfirmed_broker_position_is_not_reported_open(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    adapter.position_after_send = False
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-unconfirmed-1", 10)
    assert result["status"] == "BROKER_ACCEPTED_UNCONFIRMED"


def test_unknown_outcome_is_stored_and_never_resent(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    adapter.fail_send_with = RuntimeError("socket reset")
    inject_valid_signal(engine)
    first = engine.execute(buy_request(), "key-unknown-1", 10)
    assert first["status"] == "UNKNOWN_RECONCILE_REQUIRED"
    adapter.fail_send_with = None
    again = engine.execute(buy_request(), "key-unknown-1", 10)
    assert again["replayed"] is True
    assert len(adapter.send_calls) == 1


def test_duplicate_live_position_is_blocked(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    adapter.open_positions.append({"ticket": 7, "symbol": "XAUUSD", "side": "BUY", "volume": 0.1,
                                   "price_open": 2000, "sl": 1995, "tp": 2010, "magic": 1, "time": 0})
    inject_valid_signal(engine)
    result = engine.execute(buy_request(), "key-dup-live-1", 10)
    assert result["status"] == "REJECTED"
    assert any("already exists" in f["reason"] for f in result["failed"])
    assert adapter.send_calls == []


def test_live_close_confirms_position_gone_at_broker(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    adapter.open_positions.append({"ticket": 42, "symbol": "XAUUSD", "side": "BUY", "volume": 0.1,
                                   "price_open": 2000, "sl": 1995, "tp": 2010, "magic": 1, "time": 0})
    result = engine.close(42, None, "key-live-close-1", 10)
    assert result["status"] == "CLOSED_CONFIRMED"
    assert adapter.position_by_ticket(42) is None


def test_second_close_of_same_ticket_is_refused(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="ANALYSIS_ONLY", allow_live=True)
    engine.authorize_live("I AUTHORIZE LIVE TRADING", 5)
    engine.set_mode("LIVE")
    adapter.open_positions.append({"ticket": 43, "symbol": "XAUUSD", "side": "BUY", "volume": 0.1,
                                   "price_open": 2000, "sl": 1995, "tp": 2010, "magic": 1, "time": 0})
    engine.close(43, None, "key-dup-close-1", 10)
    second = engine.close(43, None, "key-dup-close-2", 10)
    assert second["status"] == "REJECTED"
    assert len(adapter.close_calls) == 1


# ------------------------------------------------------- verification input
def test_stale_signal_blocks_execution(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    inject_valid_signal(engine, generated_at=WED_10_UTC - 3600)
    result = engine.execute(buy_request(), "key-stale-1", 10)
    assert result["status"] == "REJECTED"
    assert any("stale" in f["reason"] for f in result["failed"])


def test_disconnected_broker_blocks_everything(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER", connected=False)
    inject_valid_signal(engine)
    assert engine.execute(buy_request(), "key-disconnected-1", 10)["status"] == "REJECTED"
    assert engine.analyze("XAUUSD")["ok"] is False
    assert engine.watchlist()[0]["available"] is None


def test_preview_reports_all_eighteen_checks(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    inject_valid_signal(engine)
    preview = engine.preview(buy_request(), 10)
    assert len(preview["checklist"]) == 18
    assert [c["name"] for c in preview["checklist"]] == CHECK_NAMES
    assert preview["would_execute_if_permitted"] is True
    assert adapter.send_calls == []


def test_every_failed_check_has_a_reason(tmp_path):
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    # A BUY whose stop sits above entry is on the wrong side and must fail the stop check.
    results = run_checks(engine._context(buy_request(stop=2000.5, target=2005), 10)[0])
    failed = [r for r in results if r.status == FAILED]
    assert any(r.name.startswith("Stop-loss") for r in failed), "wrong-side stop must fail"
    assert all(r.reason for r in failed)


# ---------------------------------------------------------- performance
def test_statistics_come_from_closed_trades_only():
    stats = _stats([100.0, -50.0, 100.0, -50.0, -50.0])
    assert stats["trades"] == 5
    assert stats["win_rate"] == pytest.approx(0.4)
    assert stats["profit_factor"] == pytest.approx(200 / 150, rel=1e-3)
    assert stats["max_consecutive_losses"] == 2
    # Equity path 100, 50, 150, 100, 50: the peak of 150 falls to 50, a drawdown of 100.
    assert stats["max_drawdown"] == pytest.approx(100.0)
    assert _stats([])["trades"] == 0


def test_end_to_end_paper_trade_from_candles(tmp_path):
    """Candles -> strategy -> verification -> paper fill, with no manual signal injection."""
    from tests.fakes import long_setup_candles
    engine, adapter = make_engine(tmp_path, startup="PAPER")
    adapter.candle_map = long_setup_candles()
    result = engine.analyze("XAUUSD")
    assert result["ok"] is True
    assert result["signal"]["valid"] is True
    stop = result["signal"]["stop_reference"] - 0.5
    entry = adapter.ask
    target = entry + 2 * (entry - stop)
    opened = engine.execute(TradeRequest("XAUUSD", "BUY", stop, target, None), "key-e2e-open-01", 10)
    assert opened["status"] == "OPENED_CONFIRMED"
    assert len(adapter.send_calls) == 1
    assert engine.positions()["live"][0]["ticket"] == opened["ticket"]
