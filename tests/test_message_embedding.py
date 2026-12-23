from datetime import UTC, datetime, timedelta

from repo import conversation_messages
from services import message_embedding
from tests import factories
from tests.conftest import unit_vec

T0 = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)


class FakeModel:
    def __init__(self):
        self.inputs: list[str] = []

    def encode(self, texts, normalize_embeddings=True, batch_size=32):
        self.inputs.extend(texts)
        return [unit_vec(i) for i in range(len(texts))]


def test_text_for_prefixes_and_orders():
    own = {"direction": "in", "text": "yes"}
    before = [
        {"direction": "out", "text": "Are you free Friday?"},
        {"direction": "in", "text": "let me check"},
    ]
    assert (
        message_embedding.text_for(own, before)
        == "me: Are you free Friday?\nthem: let me check\nthem: yes"
    )


def test_text_for_cuts_long_lines():
    out = message_embedding.text_for(
        {"direction": "in", "text": "a" * 5000}, [{"direction": "out", "text": "b" * 5000}]
    )
    assert out == "me: " + "b" * 500 + "\nthem: " + "a" * 1500


def test_embed_stores_one_row_per_text_message_and_is_repeatable(db):
    conv = factories.conversation(db)
    text_id = factories.message(db, conv, occurred_at=T0, text="hello")
    react_id = factories.message(db, conv, occurred_at=T0 + timedelta(hours=1), kind="reaction")
    empty_id = factories.message(db, conv, occurred_at=T0 + timedelta(hours=2), text="")
    ids = [text_id, react_id, empty_id]
    unknown = "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"
    assert message_embedding.embed(db, ids + [unknown], FakeModel()) == 1
    assert message_embedding.embed(db, ids, FakeModel()) == 1
    assert (
        db.execute("SELECT count(*) AS n FROM conversation_message_embeddings").fetchone()["n"] == 1
    )


def test_embed_context_ignores_messages_that_came_later(db):
    conv = factories.conversation(db)
    subject = factories.message(db, conv, occurred_at=T0, text="first")
    factories.message(db, conv, occurred_at=T0 + timedelta(minutes=1), text="second")
    fake = FakeModel()
    message_embedding.embed(db, [subject], fake)
    assert fake.inputs == ["them: first"]


def test_embed_uses_text_as_it_is_now(db):
    conv = factories.conversation(db)
    mid = factories.message(db, conv, occurred_at=T0, text="old", external_id="e-1")
    conversation_messages.upsert(
        db,
        conversation_id=conv,
        channel="imessage",
        external_id="e-1",
        direction="in",
        sender="tel:+15555550101",
        text="new",
        occurred_at=T0,
        kind="text",
        has_attachments=False,
        details={},
        raw={},
        backfill=False,
    )
    fake = FakeModel()
    message_embedding.embed(db, [mid], fake)
    assert fake.inputs == ["them: new"]


def test_embed_accepts_array_like_vectors(db):
    import numpy as np

    class NpModel:
        def encode(self, texts, normalize_embeddings=True, batch_size=32):
            return np.array([unit_vec(0) for _ in texts], dtype="float32")

    conv = factories.conversation(db)
    mid = factories.message(db, conv, occurred_at=T0, text="hi")
    assert message_embedding.embed(db, [mid], NpModel()) == 1


def test_run_drops_malformed_payloads(monkeypatch):
    from handlers import embed

    monkeypatch.setattr(embed, "get_conn", lambda: (_ for _ in ()).throw(AssertionError("opened")))
    ok = "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"
    for bad in [
        {},
        {"message_ids": "x"},
        {"message_ids": [1]},
        {"message_ids": ["nope"]},
        {"message_ids": [ok] * 101},
    ]:
        embed.run(bad, None)


class _Conn:
    """The test connection with a close that is recorded, not performed."""

    def __init__(self, db):
        self._db = db
        self.closed = 0

    def close(self):
        self.closed += 1

    def __getattr__(self, name):
        return getattr(self._db, name)


class _Recorder:
    def __init__(self):
        self.calls: list[tuple] = []

    def add(self, n, attrs=None):
        self.calls.append((n, attrs))

    def record(self, value, attrs=None):
        self.calls.append((value, attrs))


def _wire(monkeypatch, db):
    from handlers import embed

    conn = _Conn(db)
    added, lag = _Recorder(), _Recorder()
    monkeypatch.setattr(embed, "get_conn", lambda: conn)
    monkeypatch.setattr(embed.otel, "messages_embedded", added)
    monkeypatch.setattr(embed.otel, "embed_lag", lag)
    return embed, conn, added, lag


def test_run_embeds_commits_closes_and_records_metrics(db, monkeypatch):
    conv = factories.conversation(db)
    mid = factories.message(db, conv, occurred_at=T0, text="hello")
    db.commit()
    embed, conn, added, lag = _wire(monkeypatch, db)

    embed.run({"message_ids": [mid]}, FakeModel())

    db.rollback()  # only what run committed survives
    assert (
        db.execute("SELECT count(*) AS n FROM conversation_message_embeddings").fetchone()["n"] == 1
    )
    assert conn.closed == 1
    assert added.calls == [(1, {"channel": "imessage"})]
    assert len(lag.calls) == 1
    assert lag.calls[0][0] >= 0


def test_run_closes_and_raises_when_the_model_fails(db, monkeypatch):
    import pytest

    conv = factories.conversation(db)
    mid = factories.message(db, conv, occurred_at=T0, text="hello")
    db.commit()
    embed, conn, added, lag = _wire(monkeypatch, db)

    class Broken:
        def encode(self, *a, **k):
            raise RuntimeError("model down")

    with pytest.raises(RuntimeError):
        embed.run({"message_ids": [mid]}, Broken())

    assert conn.closed == 1
    assert added.calls == [] and lag.calls == []
    db.rollback()
    assert (
        db.execute("SELECT count(*) AS n FROM conversation_message_embeddings").fetchone()["n"] == 0
    )
