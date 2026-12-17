from datetime import datetime, timezone

import pytest

from repo.vectors import to_text
from services.message_ingest import (
    ANNOUNCE_COMMIT_EVERY,
    EMBED_BATCH,
    IngestBatch,
    IngestResult,
    PublishFailed,
    Rejected,
    ingest,
)
from tests.conftest import unit_vec


def t(h: int, m: int = 0) -> str:
    return datetime(2026, 12, 1, h, m, tzinfo=timezone.utc).isoformat()


def _conv(**over) -> dict:
    conv = {"external_id": "chat-guid-1", "participants": ["+1 (555) 555-0101"]}
    conv.update(over)
    return conv


def _msg(ext: str, **over) -> dict:
    msg = {
        "conversation_external_id": "chat-guid-1",
        "external_id": ext,
        "direction": "in",
        "sender": "+1 (555) 555-0101",
        "text": f"hello {ext}",
        "occurred_at": t(9),
    }
    msg.update(over)
    return msg


def _batch(
    *, channel="imessage", kind="direct", backfill=False, messages=None, conversations=None
) -> IngestBatch:
    if messages is None:
        messages = [
            _msg("m1", occurred_at=t(9)),
            _msg("m2", direction="out", sender=None, occurred_at=t(10)),
        ]
    return IngestBatch.model_validate(
        {
            "channel": channel,
            "backfill": backfill,
            "conversations": conversations or [_conv(kind=kind)],
            "messages": messages,
        }
    )


@pytest.fixture
def events() -> list[dict]:
    return []


@pytest.fixture
def embeds() -> list[list[str]]:
    return []


def count(db) -> int:
    return db.execute("SELECT count(*) AS n FROM conversation_messages").fetchone()["n"]


def _ids(db) -> list[str]:
    rows = db.execute("SELECT id FROM conversation_messages ORDER BY occurred_at").fetchall()
    return [str(r["id"]) for r in rows]


def test_stores_normalises_announces_and_requests_embedding(db, events, embeds):
    result = ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert result == IngestResult(stored=2, updated=0, duplicates=0)
    conv = db.execute("SELECT * FROM conversations").fetchone()
    assert conv["participants"] == ["tel:+15555550101"]
    rows = db.execute(
        "SELECT direction, sender FROM conversation_messages ORDER BY occurred_at"
    ).fetchall()
    assert rows == [
        {"direction": "in", "sender": "tel:+15555550101"},
        {"direction": "out", "sender": "me"},
    ]
    assert [e["event"] for e in events] == ["message_received", "message_sent"]
    assert len(embeds) == 1 and sorted(embeds[0]) == sorted(_ids(db))


def test_writes_are_committed(db, events, embeds):
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    db.rollback()
    assert count(db) == 2
    marked = db.execute(
        "SELECT count(*) AS n FROM conversation_messages"
        " WHERE announced_at IS NOT NULL AND embed_requested_at IS NOT NULL"
    ).fetchone()["n"]
    assert marked == 2


def test_same_batch_twice_stores_and_announces_once(db, events, embeds):
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    again = ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert again == IngestResult(stored=0, updated=0, duplicates=2)
    assert count(db) == 2 and len(events) == 2 and len(embeds) == 1


def test_failed_publish_is_repaired_by_the_repeat(db, events, embeds):
    calls: list[dict] = []

    def flaky(event: dict) -> None:
        calls.append(event)
        if len(calls) == 2:
            raise RuntimeError("broker down")

    with pytest.raises(PublishFailed):
        ingest(db, _batch(), publish_event=flaky, publish_embed=embeds.append)
    db.rollback()
    assert count(db) == 2
    second_id = _ids(db)[1]
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert [e["message_id"] for e in events] == [second_id]
    assert len(embeds) == 1


def test_failed_embed_publish_is_repaired_by_the_repeat(db, events, embeds):
    def broken(ids: list[str]) -> None:
        raise RuntimeError("broker down")

    with pytest.raises(PublishFailed):
        ingest(db, _batch(), publish_event=events.append, publish_embed=broken)
    db.rollback()
    assert count(db) == 2
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert len(embeds) == 1 and sorted(embeds[0]) == sorted(_ids(db))
    assert len(events) == 2


def _killed_at(db, n: int, sink: list):
    """A publisher whose request is killed at the n-th call: the work not yet
    committed is lost (rollback) before the call fails."""

    def publish(item) -> None:
        if len(sink) == n - 1:
            db.rollback()
            raise RuntimeError("killed")
        sink.append(item)

    return publish


def _marked(db, column: str) -> int:
    return db.execute(
        f"SELECT count(*) AS n FROM conversation_messages WHERE {column} IS NOT NULL"
    ).fetchone()["n"]


def test_announce_marks_are_committed_in_steps(db, events, embeds):
    messages = [_msg(f"m{i:03}", occurred_at=t(9, 0)) for i in range(200)]
    sent: list[dict] = []
    with pytest.raises(PublishFailed):
        ingest(
            db,
            _batch(messages=messages),
            publish_event=_killed_at(db, 120, sent),
            publish_embed=embeds.append,
        )
    db.rollback()
    assert ANNOUNCE_COMMIT_EVERY == 50
    assert _marked(db, "announced_at") == 100
    ingest(db, _batch(messages=messages), publish_event=events.append, publish_embed=embeds.append)
    announced = {e["message_id"] for e in sent[:100]}
    assert len(events) == 100
    assert announced.isdisjoint(e["message_id"] for e in events)


def test_embed_marks_are_committed_per_group(db, events, embeds):
    messages = [_msg(f"m{i:03}", occurred_at=t(9, 0)) for i in range(2 * EMBED_BATCH)]
    first: list[list[str]] = []
    with pytest.raises(PublishFailed):
        ingest(
            db,
            _batch(messages=messages),
            publish_event=events.append,
            publish_embed=_killed_at(db, 2, first),
        )
    db.rollback()
    assert _marked(db, "embed_requested_at") == EMBED_BATCH
    ingest(db, _batch(messages=messages), publish_event=events.append, publish_embed=embeds.append)
    assert len(embeds) == 1 and set(embeds[0]).isdisjoint(first[0])


def test_embedding_requests_are_grouped(db, events, embeds):
    messages = [_msg(f"m{i}", occurred_at=t(9, 0)) for i in range(EMBED_BATCH + 5)]
    ingest(db, _batch(messages=messages), publish_event=events.append, publish_embed=embeds.append)
    assert [len(g) for g in embeds] == [EMBED_BATCH, 5]


def test_backfill_embeds_but_never_announces_even_when_posted_live_later(db, events, embeds):
    ingest(db, _batch(backfill=True), publish_event=events.append, publish_embed=embeds.append)
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert events == [] and len(embeds) == 1


def test_whatsapp_group_rejects_the_whole_batch(db, events, embeds):
    with pytest.raises(Rejected, match="whatsapp groups are not stored"):
        ingest(
            db,
            _batch(channel="whatsapp", kind="group"),
            publish_event=events.append,
            publish_embed=embeds.append,
        )
    assert count(db) == 0
    assert db.execute("SELECT count(*) AS n FROM conversations").fetchone()["n"] == 0


def test_imessage_group_is_stored_and_linkedin_group_rejected(db, events, embeds):
    ingest(db, _batch(kind="group"), publish_event=events.append, publish_embed=embeds.append)
    assert count(db) == 2
    with pytest.raises(Rejected, match="groups are stored for imessage only"):
        ingest(
            db,
            _batch(channel="linkedin", kind="group"),
            publish_event=events.append,
            publish_embed=embeds.append,
        )


def test_odd_texts_are_stored_and_only_text_is_embedded(db, events, embeds):
    messages = [
        _msg("a", text="", has_attachments=True, occurred_at=t(9, 1)),
        _msg("b", kind="reaction", text="👍", occurred_at=t(9, 2)),
        _msg("c", text="🙂", occurred_at=t(9, 3)),
        _msg("d", text="x" * 50_000, occurred_at=t(9, 4)),
    ]
    ingest(db, _batch(messages=messages), publish_event=events.append, publish_embed=embeds.append)
    assert count(db) == 4 and len(events) == 4
    ids = _ids(db)
    assert embeds == [[ids[2], ids[3]]]
    assert [e["truncated"] for e in events] == [False, False, False, True]


def test_edited_text_updates_the_row_and_reembeds_without_reannouncing(db, events, embeds):
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    first = _ids(db)[0]
    db.execute(
        "INSERT INTO conversation_message_embeddings (message_id, embedding)"
        " VALUES (%s::uuid, %s::vector)",
        (first, to_text(unit_vec(0))),
    )
    db.commit()
    edited = _batch(messages=[_msg("m1", text="edited", occurred_at=t(9))])
    result = ingest(db, edited, publish_event=events.append, publish_embed=embeds.append)
    assert result == IngestResult(stored=0, updated=1, duplicates=0)
    db.rollback()
    row = db.execute("SELECT text FROM conversation_messages WHERE id = %s::uuid", (first,))
    assert row.fetchone()["text"] == "edited"
    assert len(events) == 2
    assert len(embeds) == 2 and embeds[1] == [first]
    left = db.execute(
        "SELECT count(*) AS n FROM conversation_message_embeddings WHERE message_id = %s::uuid",
        (first,),
    ).fetchone()["n"]
    assert left == 0


def test_same_external_id_twice_in_one_batch(db, events, embeds):
    messages = [_msg("m1", text="one"), _msg("m1", text="two"), _msg("m1", text="two")]
    result = ingest(
        db, _batch(messages=messages), publish_event=events.append, publish_embed=embeds.append
    )
    assert result == IngestResult(stored=1, updated=1, duplicates=1)
    assert count(db) == 1 and len(events) == 1 and len(embeds) == 1


def test_older_batch_does_not_move_last_message_at_backwards(db, events, embeds):
    late = _batch(messages=[_msg("m2", occurred_at=t(12))])
    early = _batch(messages=[_msg("m1", occurred_at=t(8))])
    ingest(db, late, publish_event=events.append, publish_embed=embeds.append)
    ingest(db, early, publish_event=events.append, publish_embed=embeds.append)
    last = db.execute("SELECT last_message_at FROM conversations").fetchone()["last_message_at"]
    assert last == datetime(2026, 12, 1, 12, tzinfo=timezone.utc)


GOOD = _msg("m0", occurred_at=t(8))


@pytest.mark.parametrize(
    "batch,message",
    [
        (
            lambda: _batch(messages=[GOOD, _msg("m1", conversation_external_id="chat-guid-9")]),
            "unknown conversation",
        ),
        (lambda: _batch(messages=[GOOD, _msg("m1", raw={"blob": "x" * 5000})]), "raw too large"),
        (
            lambda: _batch(messages=[GOOD, _msg("m1", sender=None)]),
            "inbound message without sender",
        ),
        (lambda: _batch(messages=[GOOD, _msg("m1", details={"service": "Fax"})]), "bad details"),
        (lambda: _batch(messages=[GOOD, _msg("m1", sender="   ")]), "bad handle"),
        (
            lambda: _batch(conversations=[_conv(participants=["mailto:nobody"])]),
            "bad handle",
        ),
    ],
)
def test_invalid_batches_are_rejected_before_any_write(db, events, embeds, batch, message):
    with pytest.raises(Rejected) as exc:
        ingest(db, batch(), publish_event=events.append, publish_embed=embeds.append)
    assert str(exc.value) == message
    assert "555" not in str(exc.value) and "nobody" not in str(exc.value)
    assert count(db) == 0
    assert db.execute("SELECT count(*) AS n FROM conversations").fetchone()["n"] == 0
    assert events == [] and embeds == []
