import os
from pathlib import Path

import pytest


def _conv(db, channel="imessage", external_id="chat-guid-1", kind="direct"):
    return db.execute(
        "INSERT INTO conversations (channel, external_id, kind) VALUES (%s, %s, %s) RETURNING id",
        (channel, external_id, kind),
    ).fetchone()["id"]


def test_conversation_unique_per_channel(db):
    _conv(db)
    _conv(db, channel="whatsapp")  # same external id, other channel: fine
    with pytest.raises(Exception):
        _conv(db)


def test_whatsapp_group_is_refused(db):
    with pytest.raises(Exception):
        _conv(db, channel="whatsapp", kind="group")


def test_email_is_not_a_stored_channel(db):
    with pytest.raises(Exception):
        _conv(db, channel="email")


def test_message_unique_per_channel_and_searchable(db):
    cid = _conv(db)
    sql = """INSERT INTO conversation_messages
             (conversation_id, channel, external_id, direction, sender, text, occurred_at)
             VALUES (%s, 'imessage', 'msg-1', 'in', 'tel:+15555550101', %s, now())"""
    db.execute(sql, (cid, "the lease renewal is due"))
    row = db.execute(
        "SELECT kind, has_attachments, backfill, announced_at, embed_requested_at, send_id "
        "FROM conversation_messages"
    ).fetchone()
    assert row == {
        "kind": "text",
        "has_attachments": False,
        "backfill": False,
        "announced_at": None,
        "embed_requested_at": None,
        "send_id": None,
    }
    hit = db.execute(
        "SELECT count(*) AS n FROM conversation_messages "
        "WHERE tsv @@ websearch_to_tsquery('simple', %s)",
        ("lease",),
    ).fetchone()
    assert hit["n"] == 1
    with pytest.raises(Exception):
        db.execute(sql, (cid, "again"))


def test_schema_applies_twice(db):
    import psycopg

    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as c:
        c.execute(Path("repo/schema.sql").read_text())
