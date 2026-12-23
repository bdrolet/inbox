"""Search the received email the classifier stores. Reads `messages`,
`message_embeddings` and `classifications`; writes nothing."""

from datetime import datetime
from typing import Any

from repo.conversation_search import raise_ef_search
from repo.vectors import to_text

# One row per email: the latest classification, or none.
_LATEST = """
  LEFT JOIN LATERAL (
      SELECT cl.category, cl.importance
        FROM classifications cl
       WHERE cl.message_id = m.id
       ORDER BY cl.created_at DESC NULLS LAST, cl.id DESC
       LIMIT 1
  ) c ON TRUE"""


def _filters(
    *,
    senders: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    where: list[str],
    params: list[Any],
) -> None:
    if senders is not None:
        where.append("lower(m.sender) = ANY(%s::text[])")
        params.append(senders)
    if after is not None:
        where.append("m.received_at > %s::timestamptz")
        params.append(after)
    if before is not None:
        where.append("m.received_at < %s::timestamptz")
        params.append(before)


def _like(query: str) -> str:
    escaped = query.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def semantic(
    conn: Any,
    vec: list[float],
    *,
    senders: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    limit: int,
) -> list[dict]:
    raise_ef_search(conn, limit)
    text = to_text(vec)
    where = ["TRUE"]
    params: list[Any] = [text]
    _filters(senders=senders, after=after, before=before, where=where, params=params)
    params.extend([text, limit])
    return conn.execute(
        f"""
        SELECT m.*, c.category, c.importance, 1 - (e.embedding <=> %s::vector) AS score
          FROM message_embeddings e
          JOIN messages m ON m.id = e.message_id
          {_LATEST}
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
    senders: list[str] | None,
    after: datetime | None,
    before: datetime | None,
    limit: int,
) -> list[dict]:
    pattern = _like(query)
    where = ["(m.subject ILIKE %s ESCAPE '\\' OR m.body ILIKE %s ESCAPE '\\')"]
    params: list[Any] = [pattern, pattern]
    _filters(senders=senders, after=after, before=before, where=where, params=params)
    params.append(limit)
    return conn.execute(
        f"""
        SELECT m.*, c.category, c.importance
          FROM messages m
          {_LATEST}
         WHERE {" AND ".join(where)}
         ORDER BY m.received_at DESC, m.id DESC
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()
