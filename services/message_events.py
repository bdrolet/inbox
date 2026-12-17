"""Build and publish message_received / message_sent events for stored
messages (the message-events topic).

Nothing here logs a payload: only the event name and message_id.
"""

import logging
from datetime import timezone

import clients.otel as otel
from clients import pubsub

logger = logging.getLogger(__name__)

TOPIC = "message-events"
TEXT_LIMIT = 10_000


def _opt_str(value) -> str | None:
    return None if value is None else str(value)


def _handle(row: dict) -> str | None:
    if row["direction"] == "in":
        return row["sender"]
    if row.get("conversation_kind") == "direct":
        participants = row.get("participants") or []
        if len(participants) == 1:
            return participants[0]
    return None


def build(row: dict) -> dict:
    """Payload for an `unannounced` row (message plus conversation_kind and
    participants)."""
    text = row["text"] or ""
    return {
        "event": "message_received" if row["direction"] == "in" else "message_sent",
        "message_id": str(row["id"]),
        "channel": row["channel"],
        "kind": row["kind"],
        "conversation_id": str(row["conversation_id"]),
        "conversation_kind": row["conversation_kind"],
        "handle": _handle(row),
        "occurred_at": row["occurred_at"].astimezone(timezone.utc).isoformat(),
        "text": text[:TEXT_LIMIT],
        "truncated": len(text) > TEXT_LIMIT,
        "send_id": _opt_str(row.get("send_id")),
    }


def publish(event: dict) -> None:
    attrs = {"event": event["event"], "channel": event["channel"]}
    try:
        pubsub.publish(TOPIC, event, attributes=attrs)
    except Exception as exc:
        otel.message_events_published.add(1, attrs | {"outcome": "error"})
        logger.error(
            "Publishing %s event failed for message_id=%s (%s)",
            event["event"],
            event["message_id"],
            type(exc).__name__,
        )
        raise
    otel.message_events_published.add(1, attrs | {"outcome": "ok"})
    logger.info("Published %s event for message_id=%s", event["event"], event["message_id"])
