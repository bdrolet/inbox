import uuid
from datetime import datetime, timedelta, timezone

import pytest
from pydantic import TypeAdapter

from models.conversation import EmailMessage, IMessageMessage, MessageOut
from services import cursors, message_ids, message_shape

T = datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc)


def test_email_id_round_trips_and_is_url_safe():
    graph_id = "AAMkAD/abc+def=="
    out = message_ids.encode_email_id(graph_id)
    assert out.startswith("e_") and not set("/+=") & set(out)
    assert message_ids.decode(out) == ("email", graph_id)


def test_decode_kinds():
    uid = "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"
    assert message_ids.decode(uid) == ("stored", uid)
    assert message_ids.decode(message_ids.encode_email_thread_id("conv=1"))[0] == "email_thread"
    with pytest.raises(ValueError):
        message_ids.decode("not-an-id")


def test_decode_returns_the_canonical_uuid_and_refuses_other_spellings():
    uid = "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"
    assert message_ids.decode(uid.upper()) == ("stored", uid)
    for spelling in (f"urn:uuid:{uid}", "{" + uid + "}", uid.replace("-", "")):
        with pytest.raises(ValueError):
            message_ids.decode(spelling)


def test_stored_row_becomes_its_channels_type():
    row = {
        "id": "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f",
        "conversation_id": "c1",
        "channel": "imessage",
        "external_id": "msg-1",
        "direction": "in",
        "sender": "tel:+15555550101",
        "text": "hi",
        "occurred_at": T,
        "kind": "text",
        "has_attachments": False,
        "send_id": None,
        "details": {"service": "SMS", "future_key": 1},
    }
    msg = message_shape.stored_message(row)
    assert isinstance(msg, IMessageMessage) and msg.imessage.service == "SMS"
    dumped = TypeAdapter(MessageOut).dump_python(msg, mode="json")
    assert dumped["channel"] == "imessage" and "whatsapp" not in dumped


def test_database_uuids_shape_to_string_ids():
    mid, cid, sid = uuid.uuid4(), uuid.uuid4(), uuid.uuid4()
    row = {
        "id": mid,
        "conversation_id": cid,
        "channel": "whatsapp",
        "external_id": "m",
        "direction": "out",
        "sender": "me",
        "text": "x",
        "occurred_at": T,
        "kind": "text",
        "has_attachments": False,
        "send_id": sid,
        "details": {},
    }
    msg = message_shape.stored_message(row)
    assert (msg.id, msg.conversation_id, msg.send_id) == (str(mid), str(cid), str(sid))
    conv = message_shape.conversation(
        {
            "id": cid,
            "channel": "whatsapp",
            "kind": "direct",
            "name": None,
            "participants": ["tel:+15555550101"],
            "last_message_at": T,
            "message_count": 3,
        }
    )
    assert conv.id == str(cid) and conv.message_count == 3


def test_classified_email_row():
    row = {
        "id": "u1",
        "external_id": "AAMk/1=",
        "sender": "Dana@Example.com",
        "subject": "Lease",
        "body": "see attached",
        "received_at": T,
        "category": "respond",
        "importance": "P1",
    }
    msg = message_shape.classified_email(row)
    assert isinstance(msg, EmailMessage)
    assert msg.sender == "mailto:dana@example.com" and msg.id == message_ids.encode_email_id(
        "AAMk/1="
    )
    assert msg.email.subject == "Lease" and msg.email.category == "respond" and msg.email.partial


def test_classified_email_with_no_body_or_subject_has_empty_text():
    row = {
        "id": "u1",
        "external_id": "AAMk/2=",
        "sender": "dana@example.com",
        "subject": None,
        "body": None,
        "received_at": T,
    }
    msg = message_shape.classified_email(row)
    assert msg.text == "" and msg.email.subject == "" and msg.email.category is None


def test_cursor_round_trip_and_bare_time():
    assert cursors.make(T, "abc") == "2026-12-01T18:30:00Z~abc"
    assert cursors.parse(cursors.make(T, "abc")) == (T, "abc")
    assert cursors.parse("2026-12-01T18:30:00Z") == (T, None)
    assert cursors.parse("2026-12-01T10:30:00-08:00") == (T, None)
    with pytest.raises(ValueError):
        cursors.parse("2026-12-01T18:30:00")
    with pytest.raises(ValueError):
        cursors.parse("garbage~x")


def test_cursor_make_converts_to_utc_and_keeps_microseconds():
    local = datetime(2026, 12, 1, 10, 30, 0, 5, tzinfo=timezone(timedelta(hours=-8)))
    assert cursors.make(local, "i") == "2026-12-01T18:30:00.000005Z~i"
