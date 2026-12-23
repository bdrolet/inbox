"""Store a batch of messages the Mac agent posts, announce the new ones and
queue them for embedding.

Safely repeatable: rows are upserted by (channel, external_id), and the
announcement and the embedding request are each marked on the row once
published, so posting the same batch again after a failed publish stores
nothing twice and publishes exactly what is still owed.

Nothing here logs or echoes message text, handles or the batch: `Rejected`
messages are fixed strings naming the rule, log lines carry counts and the
channel only.
"""

import json
import logging
from collections.abc import Callable
from typing import Any

from pydantic import (
    AwareDatetime,
    BaseModel,
    Field,
    ValidationError,
    field_validator,
    model_validator,
)

import clients.otel as otel
from clients import pubsub
from models.conversation import DETAILS, ConversationKind, Direction, MessageKind, StoredChannel
from repo import conversation_embeddings, conversation_messages, conversations
from services import handles, message_events

logger = logging.getLogger(__name__)

EMBED_TOPIC = "inbox-messages"
EMBED_BATCH = 100
# Announce marks are committed this often, so a request killed mid-batch
# (timeout, instance stop) re-announces at most this many on the repeat.
ANNOUNCE_COMMIT_EVERY = 50
RAW_LIMIT = 4_096
BATCH_LIMIT = 500
# Longer texts are stored cut here, with `raw["text_truncated"]`; the event
# still cuts at message_events.TEXT_LIMIT.
TEXT_STORE_LIMIT = 100_000


def _strip_nul(value: Any) -> Any:
    """Postgres cannot store NUL in text or jsonb: drop it from every string,
    dict key and list item, recursively."""
    if isinstance(value, str):
        return value.replace("\x00", "")
    if isinstance(value, dict):
        return {_strip_nul(k): _strip_nul(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_strip_nul(v) for v in value]
    return value


def _not_blank(value: str) -> str:
    if not value.strip():
        raise ValueError("empty id")
    return value


class ConversationIn(BaseModel):
    external_id: str = Field(min_length=1)
    kind: ConversationKind = "direct"
    name: str | None = None
    participants: list[str]

    _id = field_validator("external_id")(_not_blank)


class MessageIn(BaseModel):
    conversation_external_id: str = Field(min_length=1)
    external_id: str = Field(min_length=1)
    direction: Direction
    sender: str | None = None
    text: str = ""
    occurred_at: AwareDatetime
    kind: MessageKind = "text"
    has_attachments: bool = False
    details: dict[str, Any] = {}
    raw: dict[str, Any] = {}

    _ids = field_validator("conversation_external_id", "external_id")(_not_blank)


class IngestBatch(BaseModel):
    channel: StoredChannel
    backfill: bool = False
    conversations: list[ConversationIn] = Field(max_length=BATCH_LIMIT)
    messages: list[MessageIn] = Field(max_length=BATCH_LIMIT)

    @model_validator(mode="before")
    @classmethod
    def _no_nul(cls, data: Any) -> Any:
        return _strip_nul(data)


class IngestResult(BaseModel):
    stored: int
    updated: int
    duplicates: int


class Rejected(ValueError):
    """The batch breaks a rule; nothing was written. The message is fixed text."""


class PublishFailed(RuntimeError):
    """The rows are stored, but an announcement or embedding request is still owed."""


def request_embedding(ids: list[str]) -> None:
    pubsub.publish(EMBED_TOPIC, {"message_ids": ids}, attributes={"job": "embed"})


def _normalize(raw: str) -> str:
    try:
        return handles.normalize(raw)
    except ValueError:
        raise Rejected("bad handle") from None


def _participants(raw: list[str]) -> list[str]:
    try:
        return handles.normalize_many(raw)
    except ValueError:
        raise Rejected("bad handle") from None


def _json_size(value: dict) -> int:
    """UTF-8 bytes of `value` as JSON; ValueError for NaN or Infinity, which
    jsonb cannot hold."""
    return len(json.dumps(value, ensure_ascii=False, allow_nan=False).encode())


def _validate(
    batch: IngestBatch,
) -> tuple[list[list[str]], list[tuple[str, dict, str, dict]]]:
    """Every rule, before anything is written: the normalised participants per
    conversation and (sender, details, text, raw) per message, the text cut at
    TEXT_STORE_LIMIT."""
    known = set()
    participants = []
    for conv in batch.conversations:
        if conv.kind == "group" and batch.channel == "whatsapp":
            raise Rejected("whatsapp groups are not stored")
        if conv.kind == "group" and batch.channel != "imessage":
            raise Rejected("groups are stored for imessage only")
        participants.append(_participants(conv.participants))
        known.add(conv.external_id)
    model = DETAILS[batch.channel]
    prepared = []
    for msg in batch.messages:
        if msg.conversation_external_id not in known:
            raise Rejected("unknown conversation")
        if msg.direction == "in" and msg.sender is None:
            raise Rejected("inbound message without sender")
        try:
            raw_size = _json_size(msg.raw)
        except ValueError:
            raise Rejected("bad raw") from None
        if raw_size > RAW_LIMIT:
            raise Rejected("raw too large")
        try:
            details = model.model_validate(msg.details).model_dump(mode="json")
            _json_size(details)
        except (ValidationError, ValueError):
            raise Rejected("bad details") from None
        sender = handles.ME if msg.direction == "out" else _normalize(msg.sender or "")
        text, raw = msg.text, msg.raw
        if len(text) > TEXT_STORE_LIMIT:
            # After the size check: the flag never counts toward RAW_LIMIT.
            text, raw = text[:TEXT_STORE_LIMIT], {**raw, "text_truncated": True}
        prepared.append((sender, details, text, raw))
    return participants, prepared


def ingest(
    conn: Any,
    batch: IngestBatch,
    *,
    publish_event: Callable[[dict], None] = message_events.publish,
    publish_embed: Callable[[list[str]], None] = request_embedding,
) -> IngestResult:
    participants, prepared = _validate(batch)

    conv_ids: dict[str, str] = {}
    for conv, normalized in zip(batch.conversations, participants, strict=True):
        conv_ids[conv.external_id] = conversations.upsert(
            conn,
            channel=batch.channel,
            external_id=conv.external_id,
            kind=conv.kind,
            name=conv.name,
            participants=normalized,
        )

    ids: list[str] = []
    outcomes: list[tuple[str, str]] = []
    for msg, (sender, details, text, raw) in zip(batch.messages, prepared, strict=True):
        conv_id = conv_ids[msg.conversation_external_id]
        up = conversation_messages.upsert(
            conn,
            conversation_id=conv_id,
            channel=batch.channel,
            external_id=msg.external_id,
            direction=msg.direction,
            sender=sender,
            text=text,
            occurred_at=msg.occurred_at,
            kind=msg.kind,
            has_attachments=msg.has_attachments,
            details=details,
            raw=raw,
            backfill=batch.backfill,
        )
        if up.text_changed:
            # In the same transaction as the new text, so an embedding of the
            # old text never outlives it (a lost delete would never be redone:
            # the repeat sees the text unchanged).
            conversation_embeddings.delete(conn, up.id)
        conversations.touch_last_message(conn, conv_id, msg.occurred_at)
        ids.append(up.id)
        if up.inserted:
            outcomes.append((msg.direction, "stored"))
        elif up.text_changed:
            outcomes.append((msg.direction, "updated"))
        else:
            outcomes.append((msg.direction, "duplicate"))
    conn.commit()

    for direction, outcome in outcomes:
        otel.messages_ingested.add(
            1, {"channel": batch.channel, "direction": direction, "outcome": outcome}
        )
    result = IngestResult(
        stored=sum(1 for _, o in outcomes if o == "stored"),
        updated=sum(1 for _, o in outcomes if o == "updated"),
        duplicates=sum(1 for _, o in outcomes if o == "duplicate"),
    )
    logger.info(
        "Ingested channel=%s stored=%d updated=%d duplicates=%d",
        batch.channel,
        result.stored,
        result.updated,
        result.duplicates,
    )

    unique = list(dict.fromkeys(ids))
    try:
        _request_embeddings(conn, unique, publish_embed)
        if not batch.backfill:
            _announce(conn, unique, publish_event)
    except Exception as exc:
        logger.error(
            "Publishing for ingested channel=%s failed (%s)", batch.channel, type(exc).__name__
        )
        raise PublishFailed("publish failed") from exc
    return result


def _request_embeddings(conn: Any, ids: list[str], publish_embed: Callable) -> None:
    owed = conversation_messages.needing_embedding(conn, ids)
    try:
        for start in range(0, len(owed), EMBED_BATCH):
            group = owed[start : start + EMBED_BATCH]
            publish_embed(group)
            conversation_messages.mark_embed_requested(conn, group)
            conn.commit()
    finally:
        conn.commit()


def _announce(conn: Any, ids: list[str], publish_event: Callable) -> None:
    try:
        for n, row in enumerate(conversation_messages.unannounced(conn, ids), start=1):
            publish_event(message_events.build(row))
            conversation_messages.mark_announced(conn, str(row["id"]))
            if n % ANNOUNCE_COMMIT_EVERY == 0:
                conn.commit()
    finally:
        conn.commit()
