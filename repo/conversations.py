from datetime import datetime
from typing import Any

_COLUMNS = """c.id, c.channel, c.external_id, c.kind, c.name, c.participants,
       c.last_message_at, c.created_at,
       (SELECT count(*) FROM conversation_messages m WHERE m.conversation_id = c.id) AS message_count"""


def upsert(
    conn: Any,
    *,
    channel: str,
    external_id: str,
    kind: str,
    name: str | None,
    participants: list[str],
) -> str:
    row = conn.execute(
        """
        INSERT INTO conversations (channel, external_id, kind, name, participants)
        VALUES (%s, %s, %s, %s, %s::text[])
        ON CONFLICT (channel, external_id) DO UPDATE
            SET name = EXCLUDED.name, participants = EXCLUDED.participants
        RETURNING id
        """,
        (channel, external_id, kind, name, participants),
    ).fetchone()
    return str(row["id"])


def touch_last_message(conn: Any, conversation_id: str, occurred_at: datetime) -> None:
    conn.execute(
        """
        UPDATE conversations
           SET last_message_at = GREATEST(last_message_at, %s::timestamptz)
         WHERE id = %s::uuid
        """,
        (occurred_at, conversation_id),
    )


def get(conn: Any, conversation_id: str) -> dict | None:
    return conn.execute(
        f"SELECT {_COLUMNS} FROM conversations c WHERE c.id = %s::uuid",
        (conversation_id,),
    ).fetchone()


def list_(
    conn: Any,
    *,
    channels: list[str] | None,
    handle: str | None,
    since: datetime | None,
    before: tuple[datetime, str | None] | None,
    limit: int,
) -> list[dict]:
    where = ["TRUE"]
    params: list[Any] = []
    if channels is not None:
        where.append("c.channel = ANY(%s::text[])")
        params.append(channels)
    if handle is not None:
        where.append("%s::text = ANY(c.participants)")
        params.append(handle)
    if since is not None:
        where.append("c.last_message_at >= %s::timestamptz")
        params.append(since)
    if before is not None:
        at, last_id = before
        if last_id is None:
            where.append("c.last_message_at < %s::timestamptz")
            params.append(at)
        else:
            where.append("(c.last_message_at, c.id) < (%s::timestamptz, %s::uuid)")
            params.extend([at, last_id])
    params.append(limit)
    return conn.execute(
        f"""
        SELECT {_COLUMNS}
          FROM conversations c
         WHERE {" AND ".join(where)}
         ORDER BY c.last_message_at DESC NULLS LAST, c.id DESC
         LIMIT %s
        """,
        tuple(params),
    ).fetchall()
