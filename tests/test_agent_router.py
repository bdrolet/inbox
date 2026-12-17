import base64
import json

import pytest
from fastapi.testclient import TestClient

from api.deps import get_db
from api.main import app
from clients import pubsub


def _jwt(claims: dict) -> str:
    payload = base64.urlsafe_b64encode(json.dumps(claims).encode()).rstrip(b"=").decode()
    return f"hdr.{payload}.sig"


def _msg(ext: str, **over) -> dict:
    msg = {
        "conversation_external_id": "chat-guid-1",
        "external_id": ext,
        "direction": "in",
        "sender": "+1 (555) 555-0101",
        "text": f"hello {ext}",
        "occurred_at": "2026-12-01T09:00:00Z",
    }
    msg.update(over)
    return msg


def _body(**over) -> dict:
    body = {
        "channel": "imessage",
        "conversations": [{"external_id": "chat-guid-1", "participants": ["+1 (555) 555-0101"]}],
        "messages": [_msg("m1"), _msg("m2", direction="out", sender=None)],
    }
    body.update(over)
    return body


@pytest.fixture
def published(monkeypatch) -> list[tuple[str, dict]]:
    sent: list[tuple[str, dict]] = []
    monkeypatch.setattr(
        pubsub, "publish", lambda topic, event, attributes=None: sent.append((topic, event))
    )
    return sent


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)

    def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def count(db) -> int:
    db.rollback()
    return db.execute("SELECT count(*) AS n FROM conversation_messages").fetchone()["n"]


def test_ingest_answers_the_counts(client, db, published):
    resp = client.post("/agent/ingest", json=_body())
    assert resp.status_code == 200
    assert resp.json() == {"stored": 2, "updated": 0, "duplicates": 0}
    topics = [topic for topic, _ in published]
    assert topics == ["inbox-messages", "message-events", "message-events"]
    assert count(db) == 2


def test_failed_event_publish_is_a_503_and_keeps_the_rows(client, db, monkeypatch):
    def publish(topic, event, attributes=None):
        if topic == "message-events":
            raise RuntimeError("broker down")

    monkeypatch.setattr(pubsub, "publish", publish)
    resp = client.post("/agent/ingest", json=_body())
    assert resp.status_code == 503
    assert resp.json() == {"detail": "publish failed"}
    assert count(db) == 2


@pytest.mark.parametrize(
    "body",
    [
        _body(messages=[_msg("m1", occurred_at="2026-12-01T09:00:00")]),
        _body(messages=[_msg(f"m{i}") for i in range(501)]),
        _body(
            channel="whatsapp",
            conversations=[
                {"external_id": "chat-guid-1", "kind": "group", "participants": ["+15555550101"]}
            ],
        ),
    ],
    ids=["naive time", "501 messages", "whatsapp group"],
)
def test_invalid_batches_are_422(client, db, published, body):
    resp = client.post("/agent/ingest", json=body)
    assert resp.status_code == 422
    assert count(db) == 0 and published == []


def test_whatsapp_group_says_which_rule(client, published):
    body = _body(
        channel="whatsapp",
        conversations=[
            {"external_id": "chat-guid-1", "kind": "group", "participants": ["+15555550101"]}
        ],
    )
    assert client.post("/agent/ingest", json=body).json() == {
        "detail": "whatsapp groups are not stored"
    }


def test_caller_not_on_the_agent_list_is_403(client, db, published, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    monkeypatch.setenv("MESSAGES_AGENTS", "agent@example.com")
    headers = {"Authorization": f"Bearer {_jwt({'email': 'dana@example.com'})}"}
    resp = client.post("/agent/ingest", json=_body(), headers=headers)
    assert resp.status_code == 403
    assert count(db) == 0 and published == []


def test_listed_agent_may_ingest(client, db, published, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    monkeypatch.setenv("MESSAGES_AGENTS", "agent@example.com")
    headers = {"Authorization": f"Bearer {_jwt({'email': 'agent@example.com'})}"}
    assert client.post("/agent/ingest", json=_body(), headers=headers).status_code == 200


def test_ingest_is_not_in_the_published_schema():
    assert "/agent/ingest" not in app.openapi()["paths"]


def test_nul_in_a_batch_is_stored_without_it(client, db, published):
    body = _body(messages=[_msg("m1", text="a\u0000b", raw={"k": "\u0000v"})])
    resp = client.post("/agent/ingest", json=body)
    assert resp.status_code == 200
    db.rollback()
    row = db.execute("SELECT text, raw FROM conversation_messages").fetchone()
    assert row == {"text": "ab", "raw": {"k": "v"}}


def test_empty_external_id_is_422(client, db, published):
    resp = client.post("/agent/ingest", json=_body(messages=[_msg("")]))
    assert resp.status_code == 422
    assert count(db) == 0


def test_nan_in_raw_is_a_fixed_422(client, db, published):
    content = json.dumps(_body(messages=[_msg("m1", raw={"secret": float("nan")})]))
    resp = client.post(
        "/agent/ingest", content=content, headers={"Content-Type": "application/json"}
    )
    assert resp.status_code == 422
    assert resp.json() == {"detail": "bad raw"}
    assert count(db) == 0
