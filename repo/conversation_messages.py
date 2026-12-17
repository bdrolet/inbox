from datetime import datetime
from typing import Any, NamedTuple

from psycopg.types.json import Jsonb

_COLS = """m.id, m.conversation_id, m.channel, m.external_id, m.direction, m.sender, m.text,
       m.occurred_at, m.kind, m.has_attachments, m.send_id, m.details, m.raw, m.backfill,
       m.announced_at, m.embed_requested_at, m.created_at"""


class Upsert(NamedTuple):
    id: str
    inserted: bool
    text_changed: bool


def _cursor_clause(
    before: tuple[datetime, str | None] | None, where: list[str], params: list[Any]
) -> None:
    if before is None:
        return
    at, last_id = before
    if last_id is None:
        where.append("m.occurred_at < %s::timestamptz")
        params.append(at)
    else:
        where.append("(m.occurred_at, m.id) < (%s::timestamptz, %s::uuid)")
        params.extend([at, last_id])


def upsert(
    conn: Any,
    *,
    conversation_id: str,
    channel: str,
    external_id: str,
    direction: str,
    sender: str,
    text: str,
    occurred_at: datetime,
    kind: str,
    has_attachments: bool,
    details: dict,
    raw: dict,
    backfill: bool,
) -> Upsert:
    row = conn.execute(
        """
        WITH old AS (
            SELECT text FROM conversation_messages WHERE channel = %s AND external_id = %s
        )
        INSERT INTO conversation_messages
            (conversation_id, channel, external_id, direction, sender, text, occurred_at,
             kind, has_attachments, details, raw, backfill)
        VALUES (%s::uuid, %s, %s, %s, %s, %s, %s::timestamptz, %s, %s, %s::jsonb, %s::jsonb, %s)
        ON CONFLICT (channel, external_id) DO UPDATE
            SET text = EXCLUDED.text,
                details = EXCLUDED.details,
                raw = EXCLUDED.raw,
                has_attachments = EXCLUDED.has_attachments,
                embed_requested_at = CASE
                    WHEN conversation_messages.text IS DISTINCT FROM EXCLUDED.text THEN NULL
                    ELSE conversation_messages.embed_requested_at
                END
        RETURNING id,
                  (xmax = 0) AS inserted,
                  EXISTS (SELECT 1 FROM old WHERE old.text IS DISTINCT FROM %s) AS text_changed
        """,
        (
            channel,
            external_id,
            conversation_id,
            channel,
            external_id,
            direction,
            sender,
            text,
            occurred_at,
            kind,
            has_attachments,
            Jsonb(details),
            Jsonb(raw),
            backfill,
            text,
        ),
    ).fetchone()
    return Upsert(str(row["id"]), bool(row["inserted"]), bool(row["text_changed"]))


def get(conn: Any, message_id: str) -> dict | None:
    return conn.execute(
        f"SELECT {_COLS} FROM conversation_messages m WHERE m.id = %s::uuid",
        (message_id,),
    ).fetchone()


def around(conn: Any, message_id: str, n: int) -> tuple[list[dict], list[dict]]:
    subject = get(conn, message_id)
    if subject is None:
        return [], []
    key = (subject["conversation_id"], subject["occurred_at"], subject["id"])
    before = conn.execute(
        f"""
        SELECT {_COLS} FROM conversation_messages m
         WHERE m.conversation_id = %s::uuid AND (m.occurred_at, m.id) < (%s::timestamptz, %s::uuid)
         ORDER BY m.occurred_at DESC, m.id DESC LIMIT %s
        """,
        (str(key[0]), key[1], str(key[2]), n),
    ).fetchall()
    after = conn.execute(
        f"""
        SELECT {_COLS} FROM conversation_messages m
         WHERE m.conversation_id = %s::uuid AND (m.occurred_at, m.id) > (%s::timestamptz, %s::uuid)
         ORDER BY m.occurred_at, m.id LIMIT %s
        """,
        (str(key[0]), key[1], str(key[2]), n),
    ).fetchall()
    return list(reversed(before)), after


def for_handles(
    conn: Any,
    *,
    handles: list[str],
    channels: list[str] | None,
    direction: str | None,
    after: datetime | None,
    before: tuple[datetime, str | None] | None,
    include_groups: bool,
    limit: int,
) -> list[dict]:
    where = ["c.participants && %s::text[]"]
    params: list[Any] = [handles]
    if not include_groups:
        where.append("c.kind = 'direct'")
    if channels is not None:
        where.append("m.channel = ANY(%s::text[])")
        params.append(channels)
    if direction is not None:
        where.append("m.direction = %s")
        params.append(direction)
    if after is not None:
        where.append("m.occurred_at > %s::timestamptz")
        params.append(after)
    _cursor_clause(before, where, params)
    params.append(limit)
    return conn.execute(
        f"""
        SELECT {_COLS}, c.kind AS conversation_kind, c.participants
          FROM conversation_messages m
          JOIN conversations c ON c.id = m.conversation_id
         WHERE {" AND ".join(where)}
         ORDER BY m.occurred_at DESC, m.id DESC
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()


def for_conversation(
    conn: Any,
    conversation_id: str,
    *,
    before: tuple[datetime, str | None] | None,
    limit: int,
) -> list[dict]:
    where = ["m.conversation_id = %s::uuid"]
    params: list[Any] = [conversation_id]
    _cursor_clause(before, where, params)
    params.append(limit)
    return conn.execute(
        f"""
        SELECT {_COLS} FROM conversation_messages m
         WHERE {" AND ".join(where)}
         ORDER BY m.occurred_at DESC, m.id DESC
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()


def unannounced(conn: Any, ids: list[str]) -> list[dict]:
    return conn.execute(
        f"""
        SELECT {_COLS}, c.kind AS conversation_kind, c.participants
          FROM conversation_messages m
          JOIN conversations c ON c.id = m.conversation_id
         WHERE m.id = ANY(%s::uuid[]) AND m.announced_at IS NULL AND NOT m.backfill
         ORDER BY m.occurred_at, m.id
        """,
        (ids,),
    ).fetchall()


def mark_announced(conn: Any, message_id: str) -> None:
    conn.execute(
        "UPDATE conversation_messages SET announced_at = now() WHERE id = %s::uuid",
        (message_id,),
    )


def needing_embedding(conn: Any, ids: list[str]) -> list[str]:
    rows = conn.execute(
        """
        SELECT m.id FROM conversation_messages m
         WHERE m.id = ANY(%s::uuid[])
           AND m.kind = 'text' AND m.text <> ''
           AND m.embed_requested_at IS NULL
           AND NOT EXISTS (
               SELECT 1 FROM conversation_message_embeddings e WHERE e.message_id = m.id
           )
         ORDER BY m.occurred_at, m.id
        """,
        (ids,),
    ).fetchall()
    return [str(r["id"]) for r in rows]


def mark_embed_requested(conn: Any, ids: list[str]) -> None:
    conn.execute(
        "UPDATE conversation_messages SET embed_requested_at = now() WHERE id = ANY(%s::uuid[])",
        (ids,),
    )


def preceding(
    conn: Any, message_id: str, *, limit: int = 3, within_minutes: int = 30
) -> list[dict]:
    rows = conn.execute(
        f"""
        SELECT {_COLS}
          FROM conversation_messages s
          JOIN conversation_messages m ON m.conversation_id = s.conversation_id
         WHERE s.id = %s::uuid
           AND m.kind = 'text' AND m.text <> ''
           AND m.occurred_at < s.occurred_at
           AND m.occurred_at >= s.occurred_at - %s * interval '1 minute'
         ORDER BY m.occurred_at DESC, m.id DESC
         LIMIT %s
        """,
        (message_id, within_minutes, limit),
    ).fetchall()
    return list(reversed(rows))


def handle_counts(
    conn: Any,
    *,
    handle: str | None,
    channels: list[str] | None,
    limit: int,
    offset: int,
) -> list[dict]:
    where = ["c.kind = 'direct'"]
    params: list[Any] = []
    if handle is not None:
        # The containment test lets the planner use the GIN index on
        # participants; the equality keeps only that handle's unnested row.
        where.append("c.participants @> ARRAY[%s]::text[] AND h.handle = %s")
        params.extend([handle, handle])
    if channels is not None:
        where.append("c.channel = ANY(%s::text[])")
        params.append(channels)
    params.extend([limit, offset])
    return conn.execute(
        f"""
        SELECT h.handle, c.channel,
               count(*) FILTER (WHERE m.direction = 'in')  AS messages_in,
               count(*) FILTER (WHERE m.direction = 'out') AS messages_out,
               min(m.occurred_at) AS first_message_at,
               max(m.occurred_at) AS last_message_at
          FROM conversations c
          CROSS JOIN LATERAL unnest(c.participants) AS h(handle)
          JOIN conversation_messages m ON m.conversation_id = c.id
         WHERE {" AND ".join(where)}
         GROUP BY h.handle, c.channel
         ORDER BY max(m.occurred_at) DESC, h.handle, c.channel
         LIMIT %s OFFSET %s
        """,
        tuple(params),
    ).fetchall()
