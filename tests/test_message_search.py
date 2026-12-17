from datetime import datetime, timedelta, timezone

import pytest
from pydantic import ValidationError

from repo import conversation_embeddings, conversation_search
from repo.vectors import to_text
from services.message_search import SearchRequest, search
from tests import factories
from tests.conftest import unit_vec

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
PHONE = "tel:+15555550101"
EMAIL = "dana@example.com"


def boom(_q: str) -> list[float]:
    raise AssertionError("encode must not be called")


def _stored(db, text, vec=None, *, channel="imessage", at=T0, participants=None, conv=None):
    cid = conv or factories.conversation(db, channel=channel, participants=participants or [PHONE])
    mid = factories.message(db, cid, occurred_at=at, channel=channel, text=text)
    if vec is not None:
        conversation_embeddings.store(db, mid, vec)
    return cid, mid


def _email(db, body, vec=None, *, sender="Dana@Example.com", at=T0, category=None, subject="Lease"):
    n = db.execute("SELECT count(*) AS n FROM messages").fetchone()["n"]
    row = db.execute(
        """
        INSERT INTO messages (source, external_id, sender, subject, body, received_at)
        VALUES ('graph', %s, %s, %s, %s, %s::timestamptz) RETURNING id
        """,
        (f"AAMk-{n}", sender, subject, body, at),
    ).fetchone()
    mid = str(row["id"])
    if vec is not None:
        db.execute(
            "INSERT INTO message_embeddings (message_id, embedding) VALUES (%s::uuid, %s::vector)",
            (mid, to_text(vec)),
        )
    if category is not None:
        db.execute(
            """
            INSERT INTO classifications (message_id, category, importance, source, created_at)
            VALUES (%s::uuid, %s, 'P1', 'llm', %s::timestamptz)
            """,
            (mid, category, at),
        )
    return mid


def test_semantic_ranks_by_meaning_across_stored_and_email(db):
    _stored(db, "the lease is signed", unit_vec(0))
    _stored(db, "dinner friday?", unit_vec(1), channel="whatsapp")
    _email(db, "lease attached", unit_vec(0), category="respond")
    res = search(db, SearchRequest(query="lease"), encode=lambda q: unit_vec(0))
    top_two = {r.message.channel for r in res.results[:2]}
    assert top_two == {"imessage", "email"} and res.results[0].matched == "meaning"
    email = next(r for r in res.results if r.message.channel == "email")
    assert email.message.email.category == "respond" and email.conversation is None
    assert email.before == [] and email.after == []
    stored = next(r for r in res.results if r.message.channel == "imessage")
    assert stored.conversation is not None and stored.score == pytest.approx(1.0)
    assert stored.conversation.message_count == 1
    assert res.results[-1].message.channel == "whatsapp"


def test_email_uses_its_latest_classification_and_appears_without_one(db):
    mid = _email(db, "lease attached", unit_vec(0), category="fyi")
    db.execute(
        """
        INSERT INTO classifications (message_id, category, importance, source, created_at)
        VALUES (%s::uuid, 'respond', 'P0', 'human_correction', %s::timestamptz)
        """,
        (mid, T0 + timedelta(hours=1)),
    )
    _email(db, "another lease note", unit_vec(0), subject=None)
    res = search(db, SearchRequest(query="lease"), encode=lambda q: unit_vec(0))
    cats = sorted(
        (r.message.email.category or "-", r.message.email.importance or "-") for r in res.results
    )
    assert cats == [("-", "-"), ("respond", "P0")]


def test_email_with_no_body_does_not_break_search(db):
    _email(db, None, unit_vec(0), subject=None)
    res = search(db, SearchRequest(query="lease"), encode=lambda q: unit_vec(0))
    assert [r.message.text for r in res.results] == [""]
    res = search(db, SearchRequest(query="lease", mode="keyword"), encode=boom)
    assert res.results == []


def test_keyword_finds_the_word_and_has_no_score(db):
    _stored(db, "the lease renewal is due")
    _stored(db, "see you then")
    res = search(db, SearchRequest(query="lease", mode="keyword"), encode=boom)
    assert [r.message.text for r in res.results] == ["the lease renewal is due"]
    assert res.results[0].matched == "keyword" and res.results[0].score is None


def test_keyword_merges_stored_and_email_newest_first(db):
    _stored(db, "lease one", at=T0)
    _email(db, "about the LEASE", at=T0 + timedelta(hours=2))
    _stored(db, "lease two", at=T0 + timedelta(hours=1))
    _email(db, "nothing here", at=T0 + timedelta(hours=3), subject="hi")
    res = search(db, SearchRequest(query="lease", mode="keyword"), encode=boom)
    assert [r.message.text for r in res.results] == ["about the LEASE", "lease two", "lease one"]


def test_email_keyword_escapes_like_wildcards(db):
    _email(db, "50% off", subject="sale")
    _email(db, "500 off", subject="sale")
    res = search(db, SearchRequest(query="50%", mode="keyword", channels=["email"]), encode=boom)
    assert [r.message.text for r in res.results] == ["50% off"]


def test_keyword_of_only_punctuation_returns_nothing(db):
    _stored(db, "the lease renewal is due")
    res = search(db, SearchRequest(query="!!!", mode="keyword", channels=["imessage"]), encode=boom)
    assert res.results == []


def test_hybrid_marks_a_message_found_both_ways(db):
    _, both = _stored(db, "the lease renewal is due", unit_vec(0))
    _, meaning = _stored(db, "contract for the flat", unit_vec(1), at=T0 + timedelta(minutes=1))
    _, word = _stored(db, "lease?", None, at=T0 + timedelta(minutes=2))
    res = search(db, SearchRequest(query="lease", mode="hybrid"), encode=lambda q: unit_vec(0))
    ids = [r.message.id for r in res.results]
    assert ids[0] == both and ids.count(both) == 1 and set(ids) == {both, meaning, word}
    by_id = {r.message.id: r for r in res.results}
    assert by_id[both].matched == "both" and by_id[both].score == pytest.approx(1.0)
    assert by_id[meaning].matched == "meaning" and by_id[meaning].score is not None
    assert by_id[word].matched == "keyword" and by_id[word].score is None


def test_channel_filter_excludes_email(db):
    _stored(db, "lease on whatsapp", unit_vec(0), channel="whatsapp")
    _stored(db, "lease on imessage", unit_vec(0))
    _email(db, "lease attached", unit_vec(0))
    res = search(
        db, SearchRequest(query="lease", channels=["whatsapp"]), encode=lambda q: unit_vec(0)
    )
    assert [r.message.channel for r in res.results] == ["whatsapp"]


def test_email_only_channel_skips_stored(db):
    _stored(db, "lease on imessage", unit_vec(0))
    _email(db, "lease attached", unit_vec(0))
    res = search(db, SearchRequest(query="lease", channels=["email"]), encode=lambda q: unit_vec(0))
    assert [r.message.channel for r in res.results] == ["email"]


def test_tel_handle_filters_stored_and_skips_email(db):
    _, dana = _stored(db, "lease from dana", unit_vec(0))
    _stored(db, "lease from eli", unit_vec(0), participants=["tel:+15555550102"])
    _email(db, "lease attached", unit_vec(0))
    req = SearchRequest(query="lease", handles=["(555) 555-0101"])
    res = search(db, req, encode=lambda q: unit_vec(0))
    assert [r.message.id for r in res.results] == [dana]


def test_mailto_handle_filters_email_by_sender(db):
    _email(db, "lease from dana", unit_vec(0))
    _email(db, "lease from eli", unit_vec(0), sender="eli@example.com")
    _stored(db, "lease by text", unit_vec(0))
    req = SearchRequest(query="lease", handles=["mailto:DANA@example.com"])
    res = search(db, req, encode=lambda q: unit_vec(0))
    assert [r.message.text for r in res.results] == ["lease from dana"]
    assert res.results[0].message.sender == "mailto:dana@example.com"


def test_bad_handle_is_unprocessable(db):
    from services.message_reads import Unprocessable

    with pytest.raises(Unprocessable, match="bad handle"):
        search(db, SearchRequest(query="lease", handles=["+++"]), encode=boom)


def test_time_filters_apply_to_both_sources(db):
    _stored(db, "old lease", unit_vec(0), at=T0 - timedelta(days=2))
    _, new = _stored(db, "new lease", unit_vec(0), at=T0)
    _email(db, "old lease mail", unit_vec(0), at=T0 - timedelta(days=2))
    _email(db, "late lease mail", unit_vec(0), at=T0 + timedelta(days=2))
    req = SearchRequest(query="lease", after=T0 - timedelta(days=1), before=T0 + timedelta(days=1))
    res = search(db, req, encode=lambda q: unit_vec(0))
    assert [r.message.id for r in res.results] == [new]


def test_context_is_two_either_side(db):
    cid = factories.conversation(db)
    ids = [
        factories.message(db, cid, occurred_at=T0 + timedelta(minutes=i), text=f"line {i}")
        for i in range(7)
    ]
    conversation_embeddings.store(db, ids[3], unit_vec(0))
    res = search(db, SearchRequest(query="line"), encode=lambda q: unit_vec(0))
    hit = res.results[0]
    assert hit.message.id == ids[3]
    assert [m.id for m in hit.before] == ids[1:3] and [m.id for m in hit.after] == ids[4:6]
    assert hit.conversation is not None and hit.conversation.message_count == 7


def test_limit_caps_the_merged_list(db):
    for i in range(3):
        _stored(db, f"lease {i}", unit_vec(0), at=T0 + timedelta(minutes=i))
        _email(db, f"lease mail {i}", unit_vec(0), at=T0 + timedelta(minutes=i))
    res = search(db, SearchRequest(query="lease", limit=4), encode=lambda q: unit_vec(0))
    assert len(res.results) == 4
    res = search(
        db, SearchRequest(query="lease", mode="hybrid", limit=4), encode=lambda q: unit_vec(0)
    )
    assert len(res.results) == 4


def test_a_conversation_of_reactions_and_empty_texts_does_not_break_search(db):
    cid = factories.conversation(db)
    factories.message(db, cid, occurred_at=T0, kind="reaction", text="Loved “lease”")
    factories.message(db, cid, occurred_at=T0 + timedelta(minutes=1), text="")
    factories.message(db, cid, occurred_at=T0 + timedelta(minutes=2), kind="system", text="")
    for mode in ("semantic", "keyword", "hybrid"):
        req = SearchRequest(query="lease", mode=mode)
        assert search(db, req, encode=lambda q: unit_vec(0)).results == [], mode


def test_search_writes_nothing_to_the_classifier_tables(db):
    mid = _email(db, "lease attached", unit_vec(0), category="respond")
    _stored(db, "lease by text", unit_vec(0))

    def snapshot():
        return (
            db.execute("SELECT count(*) AS n FROM messages").fetchone()["n"],
            db.execute("SELECT count(*) AS n FROM classifications").fetchone()["n"],
            db.execute(
                "SELECT updated_at FROM message_embeddings WHERE message_id = %s::uuid", (mid,)
            ).fetchone()["updated_at"],
        )

    db.commit()
    before = snapshot()
    for mode in ("semantic", "keyword", "hybrid"):
        search(db, SearchRequest(query="lease", mode=mode), encode=lambda q: unit_vec(0))
    assert snapshot() == before


def test_ef_search_is_raised_for_the_query_and_does_not_leak(db):
    db.commit()
    conversation_search.semantic(
        db, unit_vec(0), channels=None, handles=None, after=None, before=None, limit=50
    )
    inside = db.execute("SELECT current_setting('hnsw.ef_search') AS v").fetchone()["v"]
    assert inside == "200"
    db.rollback()
    after = db.execute("SELECT current_setting('hnsw.ef_search') AS v").fetchone()["v"]
    assert after == "40"
    conversation_search.semantic(
        db, unit_vec(0), channels=None, handles=None, after=None, before=None, limit=5
    )
    assert db.execute("SELECT current_setting('hnsw.ef_search') AS v").fetchone()["v"] == "100"


@pytest.mark.parametrize(
    "body",
    [
        {"query": "  "},
        {"query": "x", "limit": 0},
        {"query": "x", "limit": 51},
        {"query": "x", "mode": "fuzzy"},
        {"query": "x", "channels": ["fax"]},
        {"query": "x", "after": "2026-12-01T09:00:00"},
    ],
)
def test_request_validation(body):
    with pytest.raises(ValidationError):
        SearchRequest.model_validate(body)


@pytest.mark.parametrize("field", ["channels", "handles"])
def test_an_empty_list_is_refused_not_treated_as_unset(field):
    with pytest.raises(ValidationError):
        SearchRequest.model_validate({"query": "x", field: []})
    assert getattr(SearchRequest.model_validate({"query": "x"}), field) is None
