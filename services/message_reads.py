"""Read stored messages and conversations: validate query values, call the repo,
shape rows into response models.

Errors are fixed strings naming the rule; a handle, a text or a query string is
never echoed or logged.
"""

from datetime import datetime
from typing import Any

from pydantic import BaseModel

from models.conversation import Channel, ConversationOut, Direction, MessageOut
from repo import conversation_messages, conversations
from services import cursors, handles, message_ids, message_shape

EMAIL_NOT_SERVED = "email is not served by this route yet"


class NotFound(Exception):
    pass


class Unprocessable(Exception):
    pass


class MessageList(BaseModel):
    messages: list[MessageOut]
    next_before: str | None


class MessageDetail(BaseModel):
    message: MessageOut
    conversation: ConversationOut | None
    before: list[MessageOut]
    after: list[MessageOut]


class ConversationList(BaseModel):
    conversations: list[ConversationOut]
    next_before: str | None


def _channels(channels: list[Channel] | None) -> list[str] | None:
    if not channels:
        return None
    if "email" in channels:
        raise Unprocessable(EMAIL_NOT_SERVED)
    return list(channels)


def _before(value: str | None) -> tuple[datetime, str | None] | None:
    if value is None:
        return None
    try:
        at, last_id = cursors.parse(value)
        if last_id is not None:
            last_id = message_ids.canonical_uuid(last_id)
    except ValueError:
        raise Unprocessable("bad before") from None
    return at, last_id


def _stored_id(id: str) -> str:
    try:
        kind, value = message_ids.decode(id)
    except ValueError:
        raise NotFound() from None
    if kind != "stored":
        raise Unprocessable(EMAIL_NOT_SERVED)
    return value


def _next_before(rows: list[dict], limit: int, time_key: str) -> str | None:
    if len(rows) != limit:
        return None
    last = rows[-1]
    if last[time_key] is None:
        return None
    return cursors.make(last[time_key], str(last["id"]))


def list_messages(
    conn: Any,
    *,
    handle: list[str],
    channel: list[Channel] | None,
    direction: Direction | None,
    after: datetime | None,
    before: str | None,
    include_groups: bool,
    limit: int,
) -> MessageList:
    if not handle:
        raise Unprocessable("handle is required")
    try:
        normalized = handles.normalize_many(handle)
    except ValueError:
        raise Unprocessable("bad handle") from None
    channels = _channels(channel)
    rows = conversation_messages.for_handles(
        conn,
        handles=normalized,
        channels=channels,
        direction=direction,
        after=after,
        before=_before(before),
        include_groups=include_groups,
        limit=limit,
    )
    return MessageList(
        messages=[message_shape.stored_message(r) for r in rows],
        next_before=_next_before(rows, limit, "occurred_at"),
    )


def get_message(conn: Any, id: str, context: int) -> MessageDetail:
    stored = _stored_id(id)
    row = conversation_messages.get(conn, stored)
    if row is None:
        raise NotFound()
    conv = conversations.get(conn, str(row["conversation_id"]))
    before: list[dict] = []
    after: list[dict] = []
    if context:
        before, after = conversation_messages.around(conn, stored, context)
    return MessageDetail(
        message=message_shape.stored_message(row),
        conversation=message_shape.conversation(conv) if conv else None,
        before=[message_shape.stored_message(r) for r in before],
        after=[message_shape.stored_message(r) for r in after],
    )


def list_conversations(
    conn: Any,
    *,
    channel: list[Channel] | None,
    handle: str | None,
    since: datetime | None,
    before: str | None,
    limit: int,
) -> ConversationList:
    channels = _channels(channel)
    normalized = None
    if handle is not None:
        try:
            normalized = handles.normalize(handle)
        except ValueError:
            raise Unprocessable("bad handle") from None
    rows = conversations.list_(
        conn,
        channels=channels,
        handle=normalized,
        since=since,
        before=_before(before),
        limit=limit,
    )
    return ConversationList(
        conversations=[message_shape.conversation(r) for r in rows],
        next_before=_next_before(rows, limit, "last_message_at") if rows else None,
    )


def get_conversation(conn: Any, id: str) -> ConversationOut:
    row = conversations.get(conn, _stored_id(id))
    if row is None:
        raise NotFound()
    return message_shape.conversation(row)


def list_conversation_messages(conn: Any, id: str, before: str | None, limit: int) -> MessageList:
    stored = _stored_id(id)
    if conversations.get(conn, stored) is None:
        raise NotFound()
    rows = conversation_messages.for_conversation(conn, stored, before=_before(before), limit=limit)
    return MessageList(
        messages=[message_shape.stored_message(r) for r in rows],
        next_before=_next_before(rows, limit, "occurred_at"),
    )
