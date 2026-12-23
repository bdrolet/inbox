import base64
import json
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api.deps import get_db
from api.main import app
from api.routers import senders as senders_router
from repo import agent_state
from services.senders import senders

NOW = datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc)


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"hdr.{payload}.sig"


def _beat(db, channel="imessage", state="ok", reason=None, sending=True, last_pass_at=NOW):
    agent_state.upsert(
        db,
        channel=channel,
        state=state,
        reason=reason,
        sending=sending,
        last_pass_at=last_pass_at,
        detail={},
    )
    db.execute(
        "UPDATE agent_state SET updated_at = %s::timestamptz WHERE channel = %s", (NOW, channel)
    )


def test_no_heartbeat_is_silent(db):
    out = senders(db, NOW, email_ok=lambda: True)
    assert [(s.channel, s.state, s.reason) for s in out] == [
        ("imessage", "silent", "no heartbeat"),
        ("whatsapp", "silent", "no heartbeat"),
        ("linkedin", "silent", "no heartbeat"),
        ("email", "ok", None),
    ]
    assert all(s.waiting == 0 for s in out)


def test_fresh_heartbeat_is_reported_and_goes_silent_after_ten_minutes(db):
    _beat(db)
    fresh = senders(db, NOW + timedelta(minutes=9), email_ok=lambda: True)[0]
    assert (fresh.channel, fresh.state, fresh.reason) == ("imessage", "ok", None)
    assert fresh.sending is True and fresh.last_read_at == NOW
    stale = senders(db, NOW + timedelta(minutes=11), email_ok=lambda: True)[0]
    assert (stale.state, stale.reason) == ("silent", "no heartbeat")
    assert stale.sending is True and stale.last_read_at == NOW


def test_paused_with_reason_is_passed_through(db):
    _beat(db, state="paused", reason="ceiling", sending=False)
    out = senders(db, NOW, email_ok=lambda: True)[0]
    assert (out.state, out.reason, out.sending) == ("paused", "ceiling", False)


def test_email_down_when_sign_in_fails(db):
    out = senders(db, NOW, email_ok=lambda: False)[3]
    assert (out.channel, out.state, out.reason) == ("email", "down", "graph sign-in failing")


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(senders_router, "email_ok", lambda: True)

    def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def _body(**over):
    ch = {
        "channel": "whatsapp",
        "state": "paused",
        "reason": "bridge down",
        "sending": False,
        "last_pass_at": "2026-12-17T12:00:00Z",
        "detail": {"passes": 3},
    }
    ch.update(over)
    return {"channels": [ch]}


def test_heartbeat_route_upserts_and_refuses_an_unknown_reason(client, db):
    assert client.post("/agent/heartbeat", json=_body()).status_code == 204
    row = agent_state.all_(db)[0]
    assert (row["channel"], row["state"], row["reason"], row["detail"]) == (
        "whatsapp",
        "paused",
        "bridge down",
        {"passes": 3},
    )
    bad = client.post("/agent/heartbeat", json=_body(reason="disk full: /Users/x"))
    assert bad.status_code == 422
    big = client.post("/agent/heartbeat", json=_body(detail={"x": "y" * 3000}))
    assert big.status_code == 422
    assert big.json() == {"detail": "detail too large"}
    naive = client.post("/agent/heartbeat", json=_body(last_pass_at="2026-12-17T12:00:00"))
    assert naive.status_code == 422
    assert [r["reason"] for r in agent_state.all_(db)] == ["bridge down"]


def test_heartbeat_detail_is_measured_in_utf8_bytes(client, db):
    ok = client.post("/agent/heartbeat", json=_body(detail={"note": "é" * 900}))
    assert ok.status_code == 204


def test_heartbeat_detail_refuses_non_finite_numbers(client, db):
    content = json.dumps(_body(detail={"n": float("nan")}))
    resp = client.post(
        "/agent/heartbeat", content=content, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.json() == {"detail": "bad detail"}
    assert agent_state.all_(db) == []


def test_senders_route_lists_four(client):
    body = client.get("/senders").json()
    assert [s["channel"] for s in body["senders"]] == [
        "imessage",
        "whatsapp",
        "linkedin",
        "email",
    ]


def test_heartbeat_needs_the_agent_and_senders_needs_a_reader(client, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    monkeypatch.setenv("MESSAGES_AGENTS", "agent@example.com")
    monkeypatch.setenv("MESSAGES_READERS", "reader@example.com")

    def h(email):
        return {"Authorization": f"Bearer {_jwt({'email': email})}"}

    assert (
        client.post("/agent/heartbeat", json=_body(), headers=h("reader@example.com")).status_code
        == 403
    )
    assert (
        client.post("/agent/heartbeat", json=_body(), headers=h("agent@example.com")).status_code
        == 204
    )
    assert client.get("/senders", headers=h("agent@example.com")).status_code == 403
    assert client.get("/senders", headers=h("reader@example.com")).status_code == 200


def test_heartbeat_is_not_in_the_published_schema():
    paths = app.openapi()["paths"]
    assert "/agent/heartbeat" not in paths and "/senders" in paths
