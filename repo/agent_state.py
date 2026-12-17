from datetime import datetime
from typing import Any

from psycopg.types.json import Jsonb


def upsert(
    conn: Any,
    *,
    channel: str,
    state: str,
    reason: str | None,
    sending: bool,
    last_pass_at: datetime | None,
    detail: dict,
) -> None:
    conn.execute(
        """
        INSERT INTO agent_state (channel, state, reason, sending, last_pass_at, detail, updated_at)
        VALUES (%s, %s, %s, %s, %s::timestamptz, %s::jsonb, now())
        ON CONFLICT (channel) DO UPDATE SET
            state = EXCLUDED.state,
            reason = EXCLUDED.reason,
            sending = EXCLUDED.sending,
            last_pass_at = EXCLUDED.last_pass_at,
            detail = EXCLUDED.detail,
            updated_at = now()
        """,
        (channel, state, reason, sending, last_pass_at, Jsonb(detail)),
    )


def all_(conn: Any) -> list[dict]:
    rows = conn.execute(
        "SELECT channel, state, reason, sending, last_pass_at, detail, updated_at FROM agent_state"
    ).fetchall()
    return [dict(r) for r in rows]
