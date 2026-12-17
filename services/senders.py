"""Per-channel sender state: the Mac agent's heartbeats, plus Graph for email."""

from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from pydantic import AwareDatetime, BaseModel

from models.conversation import Channel, SenderReason, SenderStateName
from repo import agent_state

SILENT_AFTER = timedelta(minutes=10)
ORDER: list[Channel] = ["imessage", "whatsapp", "linkedin", "email"]


class SenderOut(BaseModel):
    channel: Channel
    state: SenderStateName
    reason: SenderReason | None
    sending: bool
    waiting: int
    last_read_at: AwareDatetime | None


class SenderList(BaseModel):
    senders: list[SenderOut]


def senders(conn: Any, now: datetime, *, email_ok: Callable[[], bool]) -> list[SenderOut]:
    rows = {r["channel"]: r for r in agent_state.all_(conn)}
    out: list[SenderOut] = []
    for channel in ORDER:
        if channel == "email":
            ok = email_ok()
            out.append(
                SenderOut(
                    channel="email",
                    state="ok" if ok else "down",
                    reason=None if ok else "graph sign-in failing",
                    sending=ok,
                    waiting=0,
                    last_read_at=None,
                )
            )
            continue
        row = rows.get(channel)
        if row is None:
            out.append(
                SenderOut(
                    channel=channel,
                    state="silent",
                    reason="no heartbeat",
                    sending=False,
                    waiting=0,
                    last_read_at=None,
                )
            )
            continue
        silent = now - row["updated_at"] > SILENT_AFTER
        out.append(
            SenderOut(
                channel=channel,
                state="silent" if silent else row["state"],
                reason="no heartbeat" if silent else row["reason"],
                sending=row["sending"],
                waiting=0,
                last_read_at=row["last_pass_at"],
            )
        )
    return out
