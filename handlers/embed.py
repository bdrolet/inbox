"""Embed job: Pub/Sub attribute job=embed, data {"message_ids": [...]}."""

import logging
import uuid
from datetime import UTC, datetime

import clients.otel as otel
from clients.db import get_conn
from services import message_embedding

logger = logging.getLogger(__name__)

MAX_IDS = 100


def _valid(payload) -> list[str] | None:
    if not isinstance(payload, dict):
        return None
    ids = payload.get("message_ids")
    if not isinstance(ids, list) or len(ids) > MAX_IDS:
        return None
    if not all(isinstance(i, str) for i in ids):
        return None
    for i in ids:
        try:
            uuid.UUID(i)
        except ValueError:
            return None
    return ids


def run(payload: dict, model) -> None:
    ids = _valid(payload)
    if ids is None:
        n = len(payload.get("message_ids", [])) if isinstance(payload, dict) else 0
        logger.warning("Malformed embed job dropped (ids=%s)", n if isinstance(n, int) else 0)
        return

    def observe(row: dict) -> None:
        lag = (datetime.now(UTC) - row["created_at"]).total_seconds()
        otel.messages_embedded.add(1, {"channel": row["channel"]})
        otel.embed_lag.record(max(lag, 0.0))

    conn = get_conn()
    try:
        count = message_embedding.embed(conn, ids, model, on_embedded=observe)
        conn.commit()
    finally:
        conn.close()
    logger.info("Embedded %d of %d messages", count, len(ids))
