from datetime import datetime, timedelta, timezone
from urllib.parse import quote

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


def _seed(db, n=2, **conv):
    cid = factories.conversation(db, **conv)
    ids = [
        factories.message(
            db, cid, occurred_at=T0 + timedelta(minutes=i), channel=conv.get("channel", "imessage")
        )
        for i in range(n)
    ]
    return cid, ids


def test_list_requires_a_handle(client):
    assert client.get("/messages").status_code == 422


def test_list_rejects_bad_handle_without_echo(client):
    r = client.get("/messages", params={"handle": "+++"})
    assert r.status_code == 422
    assert r.json()["detail"] == "bad handle"


def test_list_finds_the_person_however_the_handle_is_spelled(client, db):
    _, ids = _seed(db)
    for h in ("%2B1%20(555)%20555-0101", "5555550101"):
        r = client.get(f"/messages?handle={h}")
        assert r.status_code == 200
        msgs = r.json()["messages"]
        assert [m["id"] for m in msgs] == ids[::-1]
        assert all(m["channel"] == "imessage" and "imessage" in m for m in msgs)


def test_list_across_channels_and_channel_filter(client, db):
    _seed(db)
    wa = factories.conversation(db, channel="whatsapp")
    factories.message(db, wa, occurred_at=T0 + timedelta(minutes=30), channel="whatsapp")
    r = client.get("/messages", params={"handle": PHONE})
    assert [m["channel"] for m in r.json()["messages"]] == ["whatsapp", "imessage", "imessage"]
    r = client.get("/messages", params={"handle": PHONE, "channel": "whatsapp"})
    assert [m["channel"] for m in r.json()["messages"]] == ["whatsapp"]


def test_list_bad_vocabulary_and_email_are_422(client):
    assert client.get("/messages", params={"handle": PHONE, "channel": "fax"}).status_code == 422
    r = client.get("/messages", params={"handle": PHONE, "channel": "email"})
    assert (r.status_code, r.json()["detail"]) == (422, "email is not served by this route yet")
    assert client.get("/messages", params={"handle": PHONE, "direction": "up"}).status_code == 422


def test_list_naive_or_unreadable_time_is_422(client):
    for key, value in [
        ("after", "2026-12-01T09:00:00"),
        ("after", "nope"),
        ("before", "nope"),
        ("before", "2026-12-01T09:00:00"),
    ]:
        r = client.get("/messages", params={"handle": PHONE, key: value})
        assert r.status_code == 422, (key, value)


def test_list_excludes_groups_unless_asked(client, db):
    _seed(db, 1)
    g = factories.conversation(db, kind="group", participants=[PHONE, "tel:+15555550102"])
    gid = factories.message(db, g, occurred_at=T0 + timedelta(hours=1))
    r = client.get("/messages", params={"handle": PHONE})
    assert gid not in [m["id"] for m in r.json()["messages"]]
    r = client.get("/messages", params={"handle": PHONE, "include_groups": "true"})
    assert gid in [m["id"] for m in r.json()["messages"]]


def test_list_after_and_direction(client, db):
    cid = factories.conversation(db)
    factories.message(db, cid, occurred_at=T0, direction="in")
    out = factories.message(db, cid, occurred_at=T0 + timedelta(minutes=5), direction="out")
    r = client.get("/messages", params={"handle": PHONE, "direction": "out"})
    assert [m["id"] for m in r.json()["messages"]] == [out]
    r = client.get("/messages", params={"handle": PHONE, "after": "2026-12-01T09:01:00Z"})
    assert [m["id"] for m in r.json()["messages"]] == [out]


def test_list_pages_with_next_before(client, db):
    _, ids = _seed(db, 5)
    seen, before = [], None
    for _ in range(5):
        params = {"handle": PHONE, "limit": 2}
        if before:
            params["before"] = before
        body = client.get("/messages", params=params).json()
        seen += [m["id"] for m in body["messages"]]
        before = body["next_before"]
        if before is None:
            break
    assert seen == ids[::-1]
    assert before is None


def test_next_before_is_used_exactly_as_returned_in_the_url(client, db):
    _, ids = _seed(db, 3)
    first = client.get("/messages?handle=5555550101&limit=2").json()
    nb = first["next_before"]
    assert nb.endswith(f"~{ids[1]}") and "Z~" in nb
    second = client.get(f"/messages?handle=5555550101&limit=2&before={nb}").json()
    assert [m["id"] for m in second["messages"]] == [ids[0]]
    assert second["next_before"] is None


def test_get_message_with_context(client, db):
    cid, ids = _seed(db, 3)
    r = client.get(f"/messages/{ids[1]}", params={"context": 1})
    assert r.status_code == 200
    body = r.json()
    assert body["message"]["id"] == ids[1]
    assert [m["id"] for m in body["before"]] == [ids[0]]
    assert [m["id"] for m in body["after"]] == [ids[2]]
    assert body["conversation"]["id"] == cid
    assert body["conversation"]["message_count"] == 3
    body = client.get(f"/messages/{ids[1]}").json()
    assert body["before"] == [] and body["after"] == []


def test_get_message_404_and_email_422(client):
    assert client.get("/messages/not-an-id").status_code == 404
    assert client.get("/messages/6f1c1b0e-7d57-4a55-a2b4-0f1c2d3e4f5a").status_code == 404
    for eid in ("e_QUJD", "ec_QUJD"):
        r = client.get(f"/messages/{eid}")
        assert (r.status_code, r.json()["detail"]) == (422, "email is not served by this route yet")
    assert (
        client.get("/messages/6f1c1b0e-7d57-4a55-a2b4-0f1c2d3e4f5a?context=21").status_code == 422
    )


def test_reader_list_enforced(client, db, monkeypatch):
    cid, ids = _seed(db, 1)
    monkeypatch.setenv("K_SERVICE", "inbox-api")
    monkeypatch.setenv("MESSAGES_READERS", "reader@example.com")
    for url in (
        f"/messages?handle={quote(PHONE)}",
        f"/messages/{ids[0]}",
        "/conversations",
        f"/conversations/{cid}",
        f"/conversations/{cid}/messages",
    ):
        assert client.get(url).status_code == 403, url


BAD_CURSOR = "2026-12-01T09:00:00Z~garbage"


def test_bad_cursor_id_is_422_on_messages(client, db):
    r = client.get("/messages", params={"handle": PHONE, "before": BAD_CURSOR})
    assert (r.status_code, r.json()["detail"]) == (422, "bad before")


def test_context_and_paging_stay_inside_the_conversation(client, db):
    a = factories.conversation(db)
    b = factories.conversation(db)
    a_ids, b_ids = [], []
    for i in range(3):
        a_ids.append(factories.message(db, a, occurred_at=T0 + timedelta(minutes=2 * i)))
        b_ids.append(factories.message(db, b, occurred_at=T0 + timedelta(minutes=2 * i + 1)))
    body = client.get(f"/messages/{a_ids[1]}", params={"context": 5}).json()
    got = [m["id"] for m in body["before"] + body["after"]]
    assert got == [a_ids[0], a_ids[2]]
    body = client.get(f"/conversations/{a}/messages").json()
    assert [m["id"] for m in body["messages"]] == a_ids[::-1]
