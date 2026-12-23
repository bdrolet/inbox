from datetime import timedelta

from tests import factories
from tests.test_messages_router import PHONE, T0, client  # noqa: F401


def test_conversations_list_filter_by_handle_and_since(client, db):  # noqa: F811
    a = factories.conversation(db)
    factories.message(db, a, occurred_at=T0)
    b = factories.conversation(db, participants=["tel:+15555550102"])
    factories.message(db, b, occurred_at=T0 + timedelta(days=2))
    c = factories.conversation(db, channel="whatsapp")
    factories.message(db, c, occurred_at=T0 + timedelta(days=1), channel="whatsapp")
    for conv in (a, b, c):
        from repo import conversations

        conversations.touch_last_message(db, conv, T0 + timedelta(days=0))
    body = client.get("/conversations", params={"handle": "5555550101"}).json()
    assert {x["id"] for x in body["conversations"]} == {a, c}
    body = client.get("/conversations", params={"handle": PHONE, "channel": "whatsapp"}).json()
    assert [x["id"] for x in body["conversations"]] == [c]
    since = (T0 + timedelta(hours=1)).isoformat()
    assert client.get("/conversations", params={"since": since}).json()["conversations"] == []
    assert client.get("/conversations", params={"since": "2026-12-01T00:00:00"}).status_code == 422
    assert client.get("/conversations", params={"handle": "+++"}).status_code == 422
    r = client.get("/conversations", params={"channel": "email"})
    assert r.status_code == 422


def test_conversations_page(client, db):  # noqa: F811
    from repo import conversations

    ids = []
    for i in range(3):
        cid = factories.conversation(db)
        conversations.touch_last_message(db, cid, T0 + timedelta(hours=i))
        ids.append(cid)
    first = client.get("/conversations?limit=2").json()
    assert [x["id"] for x in first["conversations"]] == ids[::-1][:2]
    second = client.get(f"/conversations?limit=2&before={first['next_before']}").json()
    assert [x["id"] for x in second["conversations"]] == [ids[0]]
    assert second["next_before"] is None


def test_conversation_messages(client, db):  # noqa: F811
    cid = factories.conversation(db)
    ids = [factories.message(db, cid, occurred_at=T0 + timedelta(minutes=i)) for i in range(3)]
    r = client.get(f"/conversations/{cid}")
    assert r.json()["id"] == cid and r.json()["message_count"] == 3
    body = client.get(f"/conversations/{cid}/messages", params={"limit": 2}).json()
    assert [m["id"] for m in body["messages"]] == ids[::-1][:2]
    nb = body["next_before"]
    body = client.get(f"/conversations/{cid}/messages?limit=2&before={nb}").json()
    assert [m["id"] for m in body["messages"]] == [ids[0]]
    assert body["next_before"] is None


def test_conversation_404(client):  # noqa: F811
    assert client.get("/conversations/not-an-id").status_code == 404
    missing = "6f1c1b0e-7d57-4a55-a2b4-0f1c2d3e4f5a"
    assert client.get(f"/conversations/{missing}").status_code == 404
    assert client.get(f"/conversations/{missing}/messages").status_code == 404
    r = client.get("/conversations/ec_QUJD")
    assert (r.status_code, r.json()["detail"]) == (422, "email is not served by this route yet")


def test_bad_cursor_id_is_422(client, db):  # noqa: F811
    cid = factories.conversation(db)
    for url in ("/conversations", f"/conversations/{cid}/messages"):
        r = client.get(url, params={"before": "2026-12-01T09:00:00Z~garbage"})
        assert (r.status_code, r.json()["detail"]) == (422, "bad before"), url
        urn = f"2026-12-01T09:00:00Z~urn:uuid:{cid}"
        r = client.get(url, params={"before": urn})
        assert (r.status_code, r.json()["detail"]) == (422, "bad before"), url


def test_empty_conversation_last_on_full_page_has_no_next_before(client, db):  # noqa: F811
    from repo import conversations

    full = factories.conversation(db)
    conversations.touch_last_message(db, full, T0)
    factories.conversation(db)  # no messages: last_message_at is NULL
    r = client.get("/conversations?limit=2")
    assert r.status_code == 200
    assert len(r.json()["conversations"]) == 2
    assert r.json()["next_before"] is None
