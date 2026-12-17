import base64
import json
import threading
import time
from datetime import datetime, timezone

import pytest
from fastapi.testclient import TestClient

import api.model
from api.deps import get_db
from api.main import app
from repo import conversation_embeddings
from tests import factories
from tests.conftest import unit_vec

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)
    monkeypatch.setattr(api.model, "encode_query", lambda q: unit_vec(0))

    def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


def _token(email: str) -> str:
    payload = base64.urlsafe_b64encode(json.dumps({"email": email}).encode()).rstrip(b"=").decode()
    return f"Bearer hdr.{payload}.sig"


def test_search_returns_hits_with_the_union_shape(client, db):
    cid = factories.conversation(db)
    factories.message(db, cid, occurred_at=T0, text="before it")
    mid = factories.message(db, cid, occurred_at=T0.replace(minute=1), text="the lease is signed")
    conversation_embeddings.store(db, mid, unit_vec(0))
    r = client.post("/messages/search", json={"query": "lease"})
    assert r.status_code == 200
    (hit,) = r.json()["results"]
    assert hit["message"]["id"] == mid and hit["message"]["channel"] == "imessage"
    assert "imessage" in hit["message"] and hit["matched"] == "meaning"
    assert hit["score"] == pytest.approx(1.0)
    assert hit["conversation"]["id"] == cid and hit["conversation"]["message_count"] == 2
    assert [m["text"] for m in hit["before"]] == ["before it"] and hit["after"] == []


def test_keyword_mode_does_not_encode(client, db, monkeypatch):
    def boom(_q):
        raise AssertionError("encode must not be called")

    monkeypatch.setattr(api.model, "encode_query", boom)
    cid = factories.conversation(db)
    factories.message(db, cid, occurred_at=T0, text="the lease renewal is due")
    r = client.post("/messages/search", json={"query": "lease", "mode": "keyword"})
    assert r.status_code == 200 and r.json()["results"][0]["score"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"query": ""},
        {"query": "   "},
        {"query": "x", "limit": 51},
        {"query": "x", "limit": 0},
        {"query": "x", "channels": ["fax"]},
        {"query": "x", "before": "2026-12-01T09:00:00"},
        {"query": "x", "channels": []},
        {"query": "x", "handles": []},
        {},
    ],
)
def test_invalid_requests_are_422(client, body):
    assert client.post("/messages/search", json=body).status_code == 422


def test_bad_handle_is_422_without_echo(client):
    r = client.post("/messages/search", json={"query": "x", "handles": ["+++"]})
    assert (r.status_code, r.json()["detail"]) == (422, "bad handle")


def test_reader_list_is_enforced(client, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    monkeypatch.setenv("MESSAGES_READERS", "reader@example.com")
    body = {"query": "lease"}
    denied = client.post(
        "/messages/search", json=body, headers={"Authorization": _token("x@example.com")}
    )
    assert denied.status_code == 403
    allowed = client.post(
        "/messages/search", json=body, headers={"Authorization": _token("reader@example.com")}
    )
    assert allowed.status_code == 200


def test_route_is_published_with_its_operation_id(client):
    op = client.get("/openapi.json").json()["paths"]["/messages/search"]["post"]
    assert op["operationId"] == "searchMessages"


def test_encode_query_loads_the_model_once_and_prefixes_the_query(monkeypatch):
    import importlib

    model_module = importlib.reload(api.model)
    loads, seen = [], []

    class FakeModel:
        def encode(self, text, normalize_embeddings=True):
            seen.append((text, normalize_embeddings))

            class Arr:
                def tolist(self):
                    return unit_vec(0)

            return Arr()

    def load():
        time.sleep(0.05)
        loads.append(1)
        return FakeModel()

    monkeypatch.setattr(model_module.bge, "load_model", load)
    threads = [
        threading.Thread(target=model_module.encode_query, args=("lease",)) for _ in range(4)
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(loads) == 1
    assert len(model_module.encode_query("lease")) == 384
    assert seen[0] == (model_module.QUERY_PREFIX + "lease", True)
    importlib.reload(api.model)
