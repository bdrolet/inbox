from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from api.deps import get_db
from api.main import app
from tests import factories

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
PHONE = "tel:+15555550101"


@pytest.fixture
def client(db, monkeypatch):
    monkeypatch.delenv("K_SERVICE", raising=False)

    def _db():
        yield db

    app.dependency_overrides[get_db] = _db
    yield TestClient(app)
    app.dependency_overrides.pop(get_db, None)


@pytest.fixture
def seeded(db):
    im = factories.conversation(db)
    for i, direction in enumerate(["in", "in", "out"]):
        factories.message(db, im, occurred_at=T0 + timedelta(minutes=i), direction=direction)
    wa = factories.conversation(db, channel="whatsapp")
    factories.message(db, wa, occurred_at=T0 + timedelta(hours=1), channel="whatsapp")


def test_list_counts_per_channel(client, seeded):
    r = client.get("/handles")
    assert r.status_code == 200
    assert r.json()["handles"] == [
        {
            "handle": PHONE,
            "channel": "whatsapp",
            "messages_in": 1,
            "messages_out": 0,
            "first_message_at": "2026-12-01T10:00:00Z",
            "last_message_at": "2026-12-01T10:00:00Z",
        },
        {
            "handle": PHONE,
            "channel": "imessage",
            "messages_in": 2,
            "messages_out": 1,
            "first_message_at": "2026-12-01T09:00:00Z",
            "last_message_at": "2026-12-01T09:02:00Z",
        },
    ]


def test_list_channel_filter_and_paging(client, seeded):
    r = client.get("/handles", params={"channel": "whatsapp"})
    assert [h["channel"] for h in r.json()["handles"]] == ["whatsapp"]
    r = client.get("/handles", params={"limit": 1, "offset": 1})
    assert [h["channel"] for h in r.json()["handles"]] == ["imessage"]
    for params in (
        {"limit": 0},
        {"limit": 501},
        {"offset": -1},
        {"channel": "fax"},
        {"channel": "email"},
    ):
        assert client.get("/handles", params=params).status_code == 422, params


def test_get_handle_any_spelling(client, seeded):
    for path in ("/handles/%2B15555550101", "/handles/tel:+15555550101", "/handles/5555550101"):
        r = client.get(path)
        assert r.status_code == 200, path
        assert [
            (h["channel"], h["messages_in"], h["messages_out"]) for h in r.json()["handles"]
        ] == [
            ("whatsapp", 1, 0),
            ("imessage", 2, 1),
        ]
    r = client.get("/handles/tel:+15555550101", params={"channel": "whatsapp"})
    assert [h["channel"] for h in r.json()["handles"]] == ["whatsapp"]


def test_get_unknown_handle_is_empty(client, seeded):
    r = client.get("/handles/tel:+15555550999")
    assert (r.status_code, r.json()) == (200, {"handles": []})


def test_get_bad_handle_is_422_without_echo(client):
    r = client.get("/handles/%20")
    assert (r.status_code, r.json()["detail"]) == (422, "bad handle")


def test_get_handle_path_may_contain_slashes(client, db):
    cid = factories.conversation(db, channel="linkedin", participants=["linkedin:dana-okafor"])
    factories.message(db, cid, occurred_at=T0, channel="linkedin")
    r = client.get("/handles/https://www.linkedin.com/in/dana-okafor/")
    assert r.status_code == 200
    assert [h["handle"] for h in r.json()["handles"]] == ["linkedin:dana-okafor"]


def test_published_path_is_the_template():
    paths = app.openapi()["paths"]
    assert "/handles/{handle}" in paths
    assert paths["/handles"]["get"]["operationId"] == "listHandles"
    assert paths["/handles/{handle}"]["get"]["operationId"] == "getHandle"


def test_reader_list_is_enforced(client, monkeypatch):
    monkeypatch.setenv("K_SERVICE", "x-api")
    monkeypatch.setenv("MESSAGES_READERS", "reader@example.com")
    for url in ("/handles", "/handles/tel:+15555550101"):
        assert client.get(url).status_code == 403, url
