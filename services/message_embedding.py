"""Embedding of stored messages: each text message with up to three messages before it."""

from collections.abc import Callable
from typing import Any

from repo import conversation_embeddings, conversation_messages

OWN_LIMIT = 1500
CONTEXT_LIMIT = 500


def _line(row: dict, limit: int) -> str:
    who = "me" if row["direction"] == "out" else "them"
    return f"{who}: {row['text'][:limit]}"


def text_for(row: dict, preceding: list[dict]) -> str:
    lines = [_line(p, CONTEXT_LIMIT) for p in preceding]
    lines.append(_line(row, OWN_LIMIT))
    return "\n".join(lines)


def embed(
    conn: Any,
    ids: list[str],
    model: Any,
    *,
    on_embedded: Callable[[dict], None] | None = None,
) -> int:
    """Embed the current text of each message; unknown ids, non-text kinds and empty
    texts are skipped. Storing is an upsert, so a repeat is harmless."""
    rows: list[dict] = []
    texts: list[str] = []
    for message_id in ids:
        row = conversation_messages.get(conn, message_id)
        if row is None or row["kind"] != "text" or not row["text"]:
            continue
        rows.append(row)
        texts.append(text_for(row, conversation_messages.preceding(conn, message_id)))
    if not rows:
        return 0
    vectors = model.encode(texts, normalize_embeddings=True, batch_size=32)
    for row, vec in zip(rows, vectors, strict=True):
        conversation_embeddings.store(conn, str(row["id"]), [float(x) for x in vec])
        if on_embedded is not None:
            on_embedded(row)
    return len(rows)
