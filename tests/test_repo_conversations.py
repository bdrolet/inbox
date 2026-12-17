from datetime import datetime, timedelta, timezone

from repo import conversation_messages as cm
from repo import conversations
from repo.vectors import to_text
from tests import factories
from tests.conftest import unit_vec

DANA = "tel:+15555550101"


def t(h: int, m: int = 0, day: int = 1) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=timezone.utc)


def _up(db, conv, ext, text="hi", **over):
    args = dict(
        conversation_id=conv,
        channel="imessage",
        external_id=ext,
        direction="in",
        sender=DANA,
        text=text,
        occurred_at=t(9),
        kind="text",
        has_attachments=False,
        details={},
        raw={},
        backfill=False,
    )
    args.update(over)
    return cm.upsert(db, **args)


def test_upsert_conversation_is_idempotent_and_updates_name(db):
    a = conversations.upsert(
        db,
        channel="imessage",
        external_id="chat-guid-1",
        kind="direct",
        name="Dana",
        participants=[DANA],
    )
    b = conversations.upsert(
        db,
        channel="imessage",
        external_id="chat-guid-1",
        kind="direct",
        name="Dana Okafor",
        participants=[DANA],
    )
    assert a == b and isinstance(a, str)
    rows = db.execute("SELECT name FROM conversations").fetchall()
    assert [r["name"] for r in rows] == ["Dana Okafor"]


def test_last_message_never_moves_backwards(db):
    c = factories.conversation(db)
    conversations.touch_last_message(db, c, t(18))
    conversations.touch_last_message(db, c, t(9))
    assert conversations.get(db, c)["last_message_at"] == t(18)


def test_message_upsert_reports_inserted_then_text_changed(db):
    c = factories.conversation(db)
    first = _up(db, c, "m1", "one")
    assert (first.inserted, first.text_changed) == (True, False)
    cm.mark_announced(db, first.id)
    again = _up(db, c, "m1", "one")
    assert again == cm.Upsert(first.id, False, False)
    cm.mark_embed_requested(db, [first.id])
    same = _up(db, c, "m1", "one")
    assert (same.inserted, same.text_changed) == (False, False)
    assert cm.get(db, first.id)["embed_requested_at"] is not None
    edited = _up(db, c, "m1", "two")
    assert (edited.inserted, edited.text_changed) == (False, True)
    row = cm.get(db, first.id)
    assert row["text"] == "two"
    assert row["announced_at"] is not None
    assert row["embed_requested_at"] is None


def test_for_handles_direct_only_by_default(db):
    direct = factories.conversation(db)
    group = factories.conversation(db, kind="group", participants=[DANA, "tel:+15555550102"])
    m1 = factories.message(db, direct, occurred_at=t(9))
    m2 = factories.message(db, group, occurred_at=t(10))
    m3 = factories.message(db, direct, occurred_at=t(11), direction="out")
    kw = dict(handles=[DANA], channels=None, direction=None, after=None, before=None, limit=10)
    ids = lambda rows: [str(r["id"]) for r in rows]  # noqa: E731
    assert ids(cm.for_handles(db, include_groups=False, **kw)) == [m3, m1]
    assert ids(cm.for_handles(db, include_groups=True, **kw)) == [m3, m2, m1]
    kw["direction"] = "out"
    assert ids(cm.for_handles(db, include_groups=True, **kw)) == [m3]


def test_for_handles_pages_by_cursor(db):
    c = factories.conversation(db)
    made = [
        (t(9), factories.message(db, c, occurred_at=t(9))),
        (t(10), factories.message(db, c, occurred_at=t(10))),
        (t(10), factories.message(db, c, occurred_at=t(10))),
        (t(10), factories.message(db, c, occurred_at=t(10))),
        (t(11), factories.message(db, c, occurred_at=t(11))),
    ]
    expected = [i for _, i in sorted(made, reverse=True)]
    seen: list[str] = []
    before = None
    for _ in range(3):
        rows = cm.for_handles(
            db,
            handles=[DANA],
            channels=None,
            direction=None,
            after=None,
            before=before,
            include_groups=False,
            limit=2,
        )
        seen += [str(r["id"]) for r in rows]
        before = (rows[-1]["occurred_at"], str(rows[-1]["id"]))
    # The three tied messages straddle the boundary between pages 1 and 2 and 2 and 3.
    assert seen == expected


def test_bare_time_cursor_is_strictly_before(db):
    c = factories.conversation(db)
    early = factories.message(db, c, occurred_at=t(9))
    factories.message(db, c, occurred_at=t(10))
    factories.message(db, c, occurred_at=t(11))
    rows = cm.for_handles(
        db,
        handles=[DANA],
        channels=None,
        direction=None,
        after=None,
        before=(t(10), None),
        include_groups=False,
        limit=10,
    )
    assert [str(r["id"]) for r in rows] == [early]
    rows = cm.for_conversation(db, c, before=(t(10), None), limit=10)
    assert [str(r["id"]) for r in rows] == [early]


def test_around(db):
    c = factories.conversation(db)
    ids = [factories.message(db, c, occurred_at=t(9 + i)) for i in range(5)]
    before, after = cm.around(db, ids[2], 2)
    assert [str(r["id"]) for r in before] == ids[:2]
    assert [str(r["id"]) for r in after] == ids[3:]


def test_unannounced_skips_backfill_and_announced(db):
    c = factories.conversation(db, kind="group", participants=[DANA, "tel:+15555550102"])
    live = factories.message(db, c, occurred_at=t(9))
    done = factories.message(db, c, occurred_at=t(10))
    old = factories.message(db, c, occurred_at=t(8), backfill=True)
    cm.mark_announced(db, done)
    rows = cm.unannounced(db, [live, done, old])
    assert [str(r["id"]) for r in rows] == [live]
    assert rows[0]["conversation_kind"] == "group"
    assert rows[0]["participants"] == [DANA, "tel:+15555550102"]


def test_needing_embedding_skips_reactions_and_empty_text(db):
    c = factories.conversation(db)
    plain = factories.message(db, c, occurred_at=t(9))
    requested = factories.message(db, c, occurred_at=t(9, 1))
    embedded = factories.message(db, c, occurred_at=t(9, 2))
    reaction = factories.message(db, c, occurred_at=t(9, 3), kind="reaction")
    empty = factories.message(db, c, occurred_at=t(9, 4), text="")
    db.execute(
        "INSERT INTO conversation_message_embeddings (message_id, embedding) VALUES (%s::uuid, %s::vector)",
        (embedded, to_text(unit_vec(0))),
    )
    ids = [plain, requested, embedded, reaction, empty]
    assert sorted(cm.needing_embedding(db, ids)) == sorted([plain, requested])
    cm.mark_embed_requested(db, [requested])
    assert cm.needing_embedding(db, ids) == [plain]


def test_preceding_uses_only_earlier_messages_within_30_minutes(db):
    c = factories.conversation(db)
    factories.message(db, c, occurred_at=t(17), text="too old")
    a = factories.message(db, c, occurred_at=t(17, 50))
    b = factories.message(db, c, occurred_at=t(17, 55))
    subject = factories.message(db, c, occurred_at=t(18))
    factories.message(db, c, occurred_at=t(18, 1), text="later")
    assert [str(r["id"]) for r in cm.preceding(db, subject)] == [a, b]
    more = [
        factories.message(db, c, occurred_at=t(17, 35) + timedelta(minutes=i)) for i in range(3)
    ]
    assert [str(r["id"]) for r in cm.preceding(db, subject)] == [more[2], a, b]


def test_handle_counts(db):
    imsg = factories.conversation(db)
    wa = factories.conversation(db, channel="whatsapp", participants=[DANA])
    group = factories.conversation(db, kind="group", participants=[DANA, "tel:+15555550102"])
    factories.message(db, imsg, occurred_at=t(9))
    factories.message(db, imsg, occurred_at=t(10))
    factories.message(db, imsg, occurred_at=t(11), direction="out")
    factories.message(db, wa, occurred_at=t(12), channel="whatsapp")
    factories.message(db, group, occurred_at=t(13))
    rows = cm.handle_counts(db, handle=None, channels=None, limit=10, offset=0)
    got = [
        (
            r["handle"],
            r["channel"],
            r["messages_in"],
            r["messages_out"],
            r["first_message_at"],
            r["last_message_at"],
        )
        for r in rows
    ]
    assert got == [
        (DANA, "whatsapp", 1, 0, t(12), t(12)),
        (DANA, "imessage", 2, 1, t(9), t(11)),
    ]
    only = cm.handle_counts(db, handle=DANA, channels=["imessage"], limit=10, offset=0)
    assert [r["channel"] for r in only] == ["imessage"]


def test_handle_counts_for_one_handle_on_two_channels(db):
    other = "tel:+15555550102"
    imsg = factories.conversation(db)
    wa = factories.conversation(db, channel="whatsapp", participants=[DANA])
    theirs = factories.conversation(db, participants=[other])
    factories.message(db, imsg, occurred_at=t(9))
    factories.message(db, wa, occurred_at=t(10), channel="whatsapp")
    factories.message(db, theirs, occurred_at=t(11))
    rows = cm.handle_counts(db, handle=DANA, channels=None, limit=10, offset=0)
    assert [(r["handle"], r["channel"]) for r in rows] == [
        (DANA, "whatsapp"),
        (DANA, "imessage"),
    ]
    assert cm.handle_counts(db, handle=other, channels=None, limit=10, offset=0)[0]["handle"] == (
        other
    )


def test_handle_counts_for_one_handle_can_use_the_participants_index(db, monkeypatch):
    seen: list[str] = []
    execute = db.execute

    def explain(sql, params=()):
        if "unnest(c.participants)" in sql:
            db.execute("SET LOCAL enable_seqscan = off")
            plan = execute("EXPLAIN " + sql, params).fetchall()
            seen.extend(str(next(iter(row.values()))) for row in plan)
        return execute(sql, params)

    monkeypatch.setattr(db, "execute", explain)
    cm.handle_counts(db, handle=DANA, channels=None, limit=10, offset=0)
    assert any("conversations_participants" in line for line in seen)
