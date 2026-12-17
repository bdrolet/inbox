"""Search stored iMessage, WhatsApp and LinkedIn messages by meaning or by word."""

from datetime import datetime
from typing import Any

from repo.conversation_messages import _COLS
from repo.vectors import to_text


def ef_search_for(limit: int) -> str:
    return str(max(100, 4 * limit))


def raise_ef_search(conn: Any, limit: int) -> None:
    # pgvector's HNSW scan filters after the index; a wider candidate list keeps a
    # filter from starving the result. Transaction-local: set_config(..., true)
    # because SET LOCAL takes no bind parameter.
    conn.execute("SELECT set_config('hnsw.ef_search', %s, true)", (ef_search_for(limit),))


def has_lexemes(conn: Any, query: str) -> bool:
    row = conn.execute(
        "SELECT numnode(websearch_to_tsquery('simple', %s)) AS n", (query,)
    ).fetchone()
    return bool(row["n"])


def _filters(
    *,
    channels: list[str] | None,
    handles: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    where: list[str],
    params: list[Any],
) -> None:
    if channels is not None:
        where.append("m.channel = ANY(%s::text[])")
        params.append(channels)
    if handles is not None:
        where.append("c.participants && %s::text[]")
        params.append(handles)
    if after is not None:
        where.append("m.occurred_at > %s::timestamptz")
        params.append(after)
    if before is not None:
        where.append("m.occurred_at < %s::timestamptz")
        params.append(before)


def semantic(
    conn: Any,
    vec: list[float],
    *,
    channels: list[str] | None,
    handles: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    limit: int,
) -> list[dict]:
    raise_ef_search(conn, limit)
    text = to_text(vec)
    where = ["TRUE"]
    params: list[Any] = [text]
    _filters(
        channels=channels, handles=handles, after=after, before=before, where=where, params=params
    )
    params.extend([text, limit])
    return conn.execute(
        f"""
        SELECT {_COLS}, 1 - (e.embedding <=> %s::vector) AS score
          FROM conversation_message_embeddings e
          JOIN conversation_messages m ON m.id = e.message_id
          JOIN conversations c ON c.id = m.conversation_id
         WHERE {" AND ".join(where)}
         ORDER BY e.embedding <=> %s::vector
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()


def keyword(
    conn: Any,
    query: str,
    *,
    channels: list[str] | None,
    handles: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    limit: int,
) -> list[dict]:
    if not has_lexemes(conn, query):
        return []
    where = ["m.kind = 'text'", "m.tsv @@ websearch_to_tsquery('simple', %s)"]
    params: list[Any] = [query]
    _filters(
        channels=channels, handles=handles, after=after, before=before, where=where, params=params
    )
    params.append(limit)
    return conn.execute(
        f"""
        SELECT {_COLS}
          FROM conversation_messages m
          JOIN conversations c ON c.id = m.conversation_id
         WHERE {" AND ".join(where)}
         ORDER BY m.occurred_at DESC, m.id DESC
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()
