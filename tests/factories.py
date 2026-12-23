"""Invented rows for repo and service tests; they call the repo functions and commit nothing."""

import itertools
from datetime import datetime

from repo import conversation_messages, conversations

_seq = itertools.count(1)


def conversation(db, **over) -> str:
    n = next(_seq)
    args = {
        "channel": "imessage",
        "external_id": f"chat-guid-{n}",
        "kind": "direct",
        "name": None,
        "participants": ["tel:+15555550101"],
    }
    args.update(over)
    return conversations.upsert(db, **args)


def message(db, conversation_id: str, *, occurred_at: datetime, **over) -> str:
    n = next(_seq)
    args = {
        "conversation_id": conversation_id,
        "channel": "imessage",
        "external_id": f"msg-{n}",
        "direction": "in",
        "sender": "tel:+15555550101",
        "text": f"hello {n}",
        "occurred_at": occurred_at,
        "kind": "text",
        "has_attachments": False,
        "details": {},
        "raw": {},
        "backfill": False,
    }
    args.update(over)
    return conversation_messages.upsert(db, **args).id
