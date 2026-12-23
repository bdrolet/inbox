"""Per-handle, per-channel message counts over stored messages.

A handle is never echoed or logged: the only error is the fixed ``bad handle``.
"""

from typing import Any

from pydantic import AwareDatetime, BaseModel

from models.conversation import StoredChannel
from repo import conversation_messages
from services import handles
from services.message_reads import Unprocessable


class HandleCount(BaseModel):
    handle: str
    channel: StoredChannel
    messages_in: int
    messages_out: int
    first_message_at: AwareDatetime
    last_message_at: AwareDatetime


class HandleList(BaseModel):
    handles: list[HandleCount]


def list_handles(
    conn: Any,
    *,
    handle: str | None,
    channel: list[StoredChannel] | None,
    limit: int,
    offset: int,
) -> HandleList:
    normalized = None
    if handle is not None:
        try:
            normalized = handles.normalize(handle)
        except ValueError:
            raise Unprocessable("bad handle") from None
    rows = conversation_messages.handle_counts(
        conn,
        handle=normalized,
        channels=list(channel) if channel else None,
        limit=limit,
        offset=offset,
    )
    return HandleList(handles=[HandleCount(**r) for r in rows])
