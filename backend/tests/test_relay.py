"""Relay tests: accounts, device keys, order lifecycle, safety rules and the HTTP surface."""
import pytest
from fastapi.testclient import TestClient

from goldsniperz.app import create_app
from goldsniperz.audit import AuditLog
from goldsniperz.relay import RelayDenied, RelayLimits, RelayStore, RelayUnavailable
from tests.fakes import FakeAdapter
from tests.test_engine_gates import make_settings

PASSWORD = "correct horse battery"
OWNER = {"Authorization": "Bearer " + "t" * 32}


class Clock:
    def __init__(self, now=1_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture()
def clock():
    return Clock()


@pytest.fixture()
def store(tmp_path, clock):
    return RelayStore(str(tmp_path / "relay.sqlite3"), clock=clock, pbkdf2_iterations=1000)


def make_user(store, email="alice@example.com"):
    uid = store.register(email, PASSWORD)
    token = store.login(email, PASSWORD)
    return uid, token


def make_device(store, uid):
    did, key = store.create_device(uid, "laptop")
    store.touch_device(did)
    return did, key


def order(store, uid, key, **kw):
    args = dict(symbol="XAUUSD", side="BUY", volume=0.10, stop_loss=1990.0, take_profit=2010.0)
    args.update(kw)
    return store.create_order(uid, key, args["symbol"], args["side"], args["volume"],
                              args["stop_loss"], args["take_profit"])


# ------------------------------------------------------------------ accounts
def test_password_is_hashed_and_email_is_normalised(tmp_path, store):
    store.register("  Alice@Example.COM ", PASSWORD)
    raw = (tmp_path / "relay.sqlite3").read_bytes()
    assert PASSWORD.encode() not in raw
    assert store.login("alice@example.com", PASSWORD)


def test_wrong_password_and_unknown_user_are_indistinguishable(store):
    store.register("alice@example.com", PASSWORD)
    with pytest.raises(PermissionError) as a:
        store.login("alice@example.com", "wrong password here")
    with pytest.raises(PermissionError) as b:
        store.login("nobody@example.com", "wrong password here")
    assert str(a.value) == str(b.value)


def test_registration_rejects_short_password_and_bad_email(store):
    with pytest.raises(ValueError):
        store.register("alice@example.com", "short")
    with pytest.raises(ValueError):
        store.register("not-an-email", PASSWORD)


def test_duplicate_email_gets_generic_message(store):
    store.register("alice@example.com", PASSWORD)
    with pytest.raises(ValueError) as exc:
        store.register("alice@example.com", PASSWORD)
    assert "Could not create" in str(exc.value)


def test_session_expires(store, clock):
    store.register("alice@example.com", PASSWORD)
    token = store.login("alice@example.com", PASSWORD)
    assert store.user_for_session(token) is not None
    clock.now += store.limits.session_hours * 3600 + 1
    assert store.user_for_session(token) is None


def test_device_key_is_stored_only_as_hash(tmp_path, store):
    uid, _ = make_user(store)
    _, key = store.create_device(uid, "laptop")
    assert key.encode() not in (tmp_path / "relay.sqlite3").read_bytes()
    assert store.device_for_key(key)["user_id"] == uid


def test_revoked_device_key_stops_working(store):
    uid, _ = make_user(store)
    did, key = store.create_device(uid, "laptop")
    assert store.revoke_device(uid, did)
    assert store.device_for_key(key) is None


def test_device_limit(store):
    uid, _ = make_user(store)
    for _ in range(store.limits.max_devices):
        store.create_device(uid, "d")
    with pytest.raises(RelayDenied):
        store.create_device(uid, "one too many")


# ------------------------------------------------------------------ order lifecycle
def test_order_needs_an_online_device(store):
    uid, _ = make_user(store)
    with pytest.raises(RelayUnavailable):
        order(store, uid, "key-0000001")


def test_full_lifecycle_delivers_once_and_records_fill(store):
    uid, _ = make_user(store)
    did, _ = make_device(store, uid)
    queued = order(store, uid, "key-0000001")
    assert queued["status"] == "QUEUED"

    leased = store.lease_next(did, uid)
    assert leased["id"] == queued["id"]
    assert store.lease_next(did, uid) is None  # never handed out twice

    done = store.report(did, queued["id"], "EXECUTED", 555, 2001.5, "filled")
    assert done["status"] == "EXECUTED" and done["ticket"] == 555
    # A duplicate report changes nothing.
    again = store.report(did, queued["id"], "REJECTED", None, None, "late")
    assert again["status"] == "EXECUTED"


def test_same_idempotency_key_replays_one_order(store):
    uid, _ = make_user(store)
    make_device(store, uid)
    a = order(store, uid, "key-same-0001")
    b = order(store, uid, "key-same-0001")
    assert a["id"] == b["id"]
    assert len(store.list_orders(uid)) == 1


def test_unpicked_order_expires_and_is_never_delivered(store, clock):
    uid, _ = make_user(store)
    did, _ = make_device(store, uid)
    queued = order(store, uid, "key-0000002")
    clock.now += store.limits.queue_seconds + 1
    store.touch_device(did)
    assert store.lease_next(did, uid) is None
    assert store.list_orders(uid)[0]["status"] == "EXPIRED"
    assert queued["id"]


def test_silent_device_makes_order_unknown_and_it_is_not_resent(store, clock):
    uid, _ = make_user(store)
    did, _ = make_device(store, uid)
    queued = order(store, uid, "key-0000003")
    store.lease_next(did, uid)
    clock.now += store.limits.lease_seconds + 1
    store.touch_device(did)
    assert store.lease_next(did, uid) is None
    assert store.list_orders(uid)[0]["status"] == "UNKNOWN"
    # When the device reports later, the truth is recorded.
    store.report(did, queued["id"], "EXECUTED", 9, 2000.0, "found after timeout")
    assert store.list_orders(uid)[0]["status"] == "EXECUTED"


def test_device_cannot_report_another_users_order(store):
    alice, _ = make_user(store, "alice@example.com")
    bob, _ = make_user(store, "bob@example.com")
    a_dev, _ = make_device(store, alice)
    b_dev, _ = make_device(store, bob)
    queued = order(store, alice, "key-0000004")
    store.lease_next(a_dev, alice)
    with pytest.raises(RelayDenied):
        store.report(b_dev, queued["id"], "EXECUTED", 1, 1.0, "")


# ------------------------------------------------------------------ safety rules
@pytest.mark.parametrize("side,sl,tp", [("BUY", 2010.0, 1990.0), ("SELL", 1990.0, 2010.0)])
def test_stops_must_be_on_the_correct_side(store, side, sl, tp):
    uid, _ = make_user(store)
    make_device(store, uid)
    with pytest.raises(ValueError):
        order(store, uid, "key-0000005", side=side, stop_loss=sl, take_profit=tp)


def test_volume_cap(store):
    uid, _ = make_user(store)
    make_device(store, uid)
    with pytest.raises(ValueError):
        order(store, uid, "key-0000006", volume=store.limits.max_volume + 0.01)


def test_operator_halt_blocks_new_orders_and_delivery(store):
    uid, _ = make_user(store)
    did, _ = make_device(store, uid)
    order(store, uid, "key-0000007")
    store.set_halted(True)
    assert store.lease_next(did, uid) is None
    with pytest.raises(RelayDenied):
        order(store, uid, "key-0000008")
    store.set_halted(False)
    assert store.lease_next(did, uid) is not None


def test_user_pause_blocks_their_own_orders(store):
    uid, _ = make_user(store)
    make_device(store, uid)
    store.set_paused(uid, True)
    with pytest.raises(RelayDenied):
        order(store, uid, "key-0000009")


def test_orders_per_minute_limit(store):
    store.limits.orders_per_minute = 2
    uid, _ = make_user(store)
    make_device(store, uid)
    store.limits.max_open_orders = 10
    order(store, uid, "key-000000a1")
    order(store, uid, "key-000000a2")
    with pytest.raises(Exception) as exc:
        order(store, uid, "key-000000a3")
    assert "Too many orders" in str(exc.value)


def test_open_orders_limit(store):
    uid, _ = make_user(store)
    make_device(store, uid)
    for i in range(store.limits.max_open_orders):
        order(store, uid, f"key-open-{i:04d}")
    with pytest.raises(RelayDenied):
        order(store, uid, "key-open-9999")


# ------------------------------------------------------------------ HTTP surface
@pytest.fixture()
def client(tmp_path):
    settings = make_settings(tmp_path, startup="ANALYSIS_ONLY", allow_live=False)
    relay = RelayStore(settings.db_path, pbkdf2_iterations=1000)
    app = create_app(settings=settings, adapter=FakeAdapter(0, connected=False),
                     audit=AuditLog(settings.db_path), start_background=False, relay_store=relay)
    return TestClient(app)


def sign_in(client, email="alice@example.com"):
    client.post("/api/relay/auth/register", json={"email": email, "password": PASSWORD})
    r = client.post("/api/relay/auth/login", json={"email": email, "password": PASSWORD})
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_http_full_flow(client):
    me = sign_in(client)
    device = client.post("/api/relay/devices", json={"name": "pc"}, headers=me).json()
    dev = {"Authorization": f"Bearer {device['key']}"}
    assert client.get("/api/relay/device/next?format=kv", headers=dev).text == "NONE"

    body = {"symbol": "xauusd", "side": "BUY", "volume": 0.1, "stop_loss": 1990, "take_profit": 2010}
    headers = {**me, "Idempotency-Key": "http-key-00001"}
    r = client.post("/api/relay/orders", json=body, headers=headers)
    assert r.status_code == 201
    assert r.json()["symbol"] == "XAUUSD"

    kv = client.get("/api/relay/device/next?format=kv", headers=dev).text
    assert kv.startswith("id=")
    order_id = dict(line.split("=", 1) for line in kv.splitlines())["id"]
    result = {"order_id": order_id, "status": "EXECUTED", "ticket": 42, "fill_price": 2000.1}
    assert client.post("/api/relay/device/result", json=result, headers=dev).json()["status"] == "EXECUTED"
    assert client.get("/api/relay/orders", headers=me).json()["orders"][0]["status"] == "EXECUTED"


def test_http_rejects_unknown_fields_such_as_passwords(client):
    me = sign_in(client)
    body = {"symbol": "XAUUSD", "side": "BUY", "volume": 0.1, "stop_loss": 1990, "take_profit": 2010,
            "broker_password": "should never be accepted"}
    r = client.post("/api/relay/orders", json=body, headers={**me, "Idempotency-Key": "http-key-00002"})
    assert r.status_code == 422


def test_http_requires_sign_in_and_device_key(client):
    assert client.get("/api/relay/me").status_code == 401
    assert client.get("/api/relay/device/next").status_code == 401


def test_http_order_without_device_is_conflict(client):
    me = sign_in(client)
    body = {"symbol": "XAUUSD", "side": "BUY", "volume": 0.1, "stop_loss": 1990, "take_profit": 2010}
    r = client.post("/api/relay/orders", json=body, headers={**me, "Idempotency-Key": "http-key-00003"})
    assert r.status_code == 409


def test_owner_halt_needs_operator_token(client):
    assert client.put("/api/relay/halt", json={"halted": True}).status_code == 401
    assert client.put("/api/relay/halt", json={"halted": True}, headers=OWNER).json()["halted"] is True


def test_env_file_is_loaded_without_overriding_real_variables(tmp_path, monkeypatch):
    from goldsniperz.config import load_env_file
    env = tmp_path / ".env"
    env.write_text('# comment\nGS_TEST_NEW=hello\nGS_TEST_SET=from-file\nGS_TEST_QUOTED="quoted value"\n', encoding="utf-8")
    monkeypatch.setenv("GS_TEST_SET", "from-shell")
    monkeypatch.delenv("GS_TEST_NEW", raising=False)
    monkeypatch.delenv("GS_TEST_QUOTED", raising=False)
    loaded = load_env_file(env)
    import os
    assert os.environ["GS_TEST_NEW"] == "hello"
    assert os.environ["GS_TEST_SET"] == "from-shell"
    assert os.environ["GS_TEST_QUOTED"] == "quoted value"
    assert "GS_TEST_SET" not in loaded
