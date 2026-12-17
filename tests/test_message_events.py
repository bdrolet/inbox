import logging
import uuid
from datetime import datetime, timedelta, timezone

import pytest

from services import message_events


def _row(**over):
    row = {
        "id": "m1",
        "conversation_id": "c1",
        "channel": "imessage",
        "direction": "in",
        "sender": "tel:+15555550101",
        "text": "hi",
        "occurred_at": datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc),
        "kind": "text",
        "send_id": None,
        "conversation_kind": "direct",
        "participants": ["tel:+15555550101"],
    }
    row.update(over)
    return row


def test_received_payload_is_exact():
    assert message_events.build(_row(direction="in")) == {
        "event": "message_received",
        "message_id": "m1",
        "channel": "imessage",
        "kind": "text",
        "conversation_id": "c1",
        "conversation_kind": "direct",
        "handle": "tel:+15555550101",
        "occurred_at": "2026-12-01T18:30:00+00:00",
        "text": "hi",
        "truncated": False,
        "send_id": None,
    }


def test_occurred_at_is_utc_whatever_the_session_zone():
    local = datetime(2026, 12, 1, 10, 30, tzinfo=timezone(timedelta(hours=-8)))
    assert message_events.build(_row(occurred_at=local))["occurred_at"] == (
        "2026-12-01T18:30:00+00:00"
    )


def test_uuids_become_strings_and_payload_is_json():
    import json

    mid, cid, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    event = message_events.build(_row(id=mid, conversation_id=cid, send_id=sid))
    assert (event["message_id"], event["conversation_id"], event["send_id"]) == (
        str(mid),
        str(cid),
        str(sid),
    )
    json.dumps(event)


def test_sent_handle_is_the_recipient_and_none_for_a_group():
    assert message_events.build(_row(direction="out", sender="me"))["handle"] == "tel:+15555550101"
    group = _row(
        direction="out",
        sender="me",
        conversation_kind="group",
        participants=["tel:+15555550101", "tel:+15555550102"],
    )
    assert message_events.build(group)["handle"] is None


@pytest.mark.parametrize("participants", [[], ["tel:+15555550101", "tel:+15555550102"]])
def test_sent_direct_with_odd_participants_has_no_handle(participants):
    row = _row(direction="out", sender="me", participants=participants)
    assert message_events.build(row)["handle"] is None


def test_long_text_is_cut_and_flagged():
    event = message_events.build(_row(text="x" * 50_000))
    assert len(event["text"]) == 10_000 and event["truncated"] is True


def test_reaction_and_empty_text_are_published_as_they_are():
    assert message_events.build(_row(kind="reaction", text="👍"))["kind"] == "reaction"
    assert message_events.build(_row(text=""))["text"] == ""


def test_publish_sets_attributes_and_never_logs_text(monkeypatch, caplog):
    calls = []
    monkeypatch.setattr(
        message_events.pubsub,
        "publish",
        lambda topic, event, attributes=None: calls.append((topic, event, attributes)),
    )
    event = message_events.build(_row(text="zebra-secret"))
    with caplog.at_level(logging.DEBUG):
        message_events.publish(event)
    assert calls == [
        ("message-events", event, {"event": "message_received", "channel": "imessage"})
    ]
    assert "zebra-secret" not in caplog.text and "tel:" not in caplog.text


def test_publish_failure_raises_without_logging_payload(monkeypatch, caplog):
    def boom(topic, event, attributes=None):
        raise RuntimeError("tel:+15555550101 zebra-secret")

    monkeypatch.setattr(message_events.pubsub, "publish", boom)
    with caplog.at_level(logging.DEBUG), pytest.raises(RuntimeError):
        message_events.publish(message_events.build(_row(text="zebra-secret")))
    assert "zebra-secret" not in caplog.text and "tel:" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_pubsub_attributes_merge_with_trace_keys_winning(monkeypatch):
    from clients import pubsub

    seen = {}

    class Fut:
        def result(self, timeout=None):
            return None

    class Pub:
        def topic_path(self, p, t):
            return f"{p}/{t}"

        def publish(self, path, data, **attrs):
            seen.update(attrs)
            return Fut()

    monkeypatch.setenv("GCP_PROJECT_ID", "p")
    monkeypatch.setattr(pubsub, "_publisher", Pub())
    monkeypatch.setattr(pubsub, "_topic_paths", {})
    monkeypatch.setattr(pubsub, "inject", lambda c: c.update({"traceparent": "T"}))
    pubsub.publish("t", {}, attributes={"event": "e", "traceparent": "mine"})
    assert seen == {"event": "e", "traceparent": "T"}
