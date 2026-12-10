"""HTTP surface tests: authentication, validation, and that write routes respect the gates."""
import pytest
from fastapi.testclient import TestClient

from goldsniperz.app import create_app
from goldsniperz.audit import AuditLog
from tests.fakes import FakeAdapter
from tests.test_engine_gates import make_settings

TOKEN = "t" * 32
AUTH = {"Authorization": f"Bearer {TOKEN}"}


@pytest.fixture()
def client(tmp_path):
    settings = make_settings(tmp_path, startup="ANALYSIS_ONLY", allow_live=False)
    app = create_app(settings=settings, adapter=FakeAdapter(0, connected=False),
                     audit=AuditLog(settings.db_path), start_background=False)
    return TestClient(app)


def test_health_is_public(client):
    assert client.get("/api/health").status_code == 200


def test_protected_routes_require_token(client):
    assert client.get("/api/status").status_code == 401
    assert client.get("/api/status", headers={"Authorization": "Bearer wrong"}).status_code == 401


def test_status_reports_safe_defaults(client):
    body = client.get("/api/status", headers=AUTH).json()
    assert body["mode"] == "ANALYSIS_ONLY"
    assert body["live_authorized"] is False
    assert body["connection"] in ("DISCONNECTED", "ERROR")
    assert body["emergency_stop"] is False
    assert body["existing_position_policy"] == "HOLD"
    assert "password" not in str(body).lower()


def test_account_is_unavailable_without_terminal(client):
    body = client.get("/api/account", headers=AUTH).json()
    assert body["available"] is False
    assert body["account"] is None


def test_execute_requires_idempotency_key(client):
    body = {"symbol": "XAUUSD", "side": "BUY", "stop_loss": 1995, "take_profit": 2010}
    r = client.post("/api/trades/execute", json=body, headers=AUTH)
    assert r.status_code == 400


def test_execute_validates_input(client):
    bad = {"symbol": "XAU;DROP", "side": "BUY", "stop_loss": -1, "take_profit": 2010}
    headers = {**AUTH, "Idempotency-Key": "abcdefgh-1"}
    assert client.post("/api/trades/execute", json=bad, headers=headers).status_code == 422


def test_live_mode_cannot_be_enabled_by_api_without_operator_flag(client):
    r = client.post("/api/agent/mode", json={"mode": "LIVE"}, headers=AUTH)
    assert r.status_code == 403


def test_live_authorization_refused_without_operator_flag(client):
    r = client.post("/api/agent/authorize", json={"confirmation": "I AUTHORIZE LIVE TRADING"}, headers=AUTH)
    assert r.status_code == 403


def test_emergency_stop_activates_and_resume_needs_phrase(client):
    on = client.post("/api/emergency-stop", json={"active": True, "reason": "test"}, headers=AUTH)
    assert on.status_code == 200 and on.json()["emergency_stop"] is True
    assert client.post("/api/emergency-stop", json={"active": False}, headers=AUTH).status_code == 403
    off = client.post("/api/emergency-stop", json={"active": False, "confirmation": "RESUME ENTRIES"}, headers=AUTH)
    assert off.status_code == 200


def test_activity_and_audit_export(client):
    assert client.get("/api/agent/activity", headers=AUTH).status_code == 200
    audit = client.get("/api/audit/export", headers=AUTH).json()
    assert "events" in audit


def test_risk_limits_round_trip_and_reject_bad_values(client):
    assert client.get("/api/risk/limits", headers=AUTH).json()["max_risk_per_trade_pct"] == 0.5
    bad = client.put("/api/risk/limits", json={"updates": {"max_risk_per_trade_pct": 99}}, headers=AUTH)
    assert bad.status_code == 422
    good = client.put("/api/risk/limits", json={"updates": {"max_risk_per_trade_pct": 0.25}}, headers=AUTH)
    assert good.json()["max_risk_per_trade_pct"] == 0.25


def test_websocket_rejects_missing_token(client):
    with client.websocket_connect("/ws") as ws:
        ws.send_json({"token": "nope"})
        msg = ws.receive_json()
        assert msg["type"] == "error"


def test_backend_serves_the_dashboard_and_keeps_api_routes(client):
    page = client.get("/")
    assert page.status_code == 200 and "<html" in page.text.lower()
    assert page.headers["cache-control"] == "no-cache"
    assert client.get("/api/health").json()["ok"] is True
    assert client.get("/api/does-not-exist").status_code == 404
    assert client.get("/../.env").status_code in (400, 404)   # nothing outside docs/ is reachable
