"""Routes the Mac agent calls. Never in the published schema."""

import json
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Response
from pydantic import AwareDatetime, BaseModel, field_validator

import clients.otel as otel
from api.access import require_agent
from api.deps import get_db
from models.conversation import AgentState, SenderReason, StoredChannel
from repo import agent_state
from services import message_ingest
from services.message_ingest import IngestBatch, IngestResult

router = APIRouter(dependencies=[Depends(require_agent)])


@router.post(
    "/agent/ingest",
    operation_id="agentIngest",
    response_model=IngestResult,
    include_in_schema=False,
)
def ingest(batch: IngestBatch, conn: Any = Depends(get_db)) -> IngestResult:
    try:
        return message_ingest.ingest(conn, batch)
    except message_ingest.Rejected as exc:
        raise HTTPException(422, str(exc)) from None
    except message_ingest.PublishFailed:
        raise HTTPException(503, "publish failed") from None
    finally:
        otel.flush()


class ChannelHeartbeat(BaseModel):
    channel: StoredChannel
    state: AgentState
    reason: SenderReason | None = None
    sending: bool
    last_pass_at: AwareDatetime | None = None
    detail: dict = {}

    @field_validator("detail")
    @classmethod
    def _detail_size(cls, value: dict) -> dict:
        if len(json.dumps(value).encode()) > 2048:
            raise ValueError("detail too large")
        return value


class Heartbeat(BaseModel):
    channels: list[ChannelHeartbeat]


@router.post(
    "/agent/heartbeat",
    operation_id="agentHeartbeat",
    status_code=204,
    response_class=Response,
    include_in_schema=False,
)
def heartbeat(body: Heartbeat, conn: Any = Depends(get_db)) -> Response:
    try:
        for ch in body.channels:
            agent_state.upsert(
                conn,
                channel=ch.channel,
                state=ch.state,
                reason=ch.reason,
                sending=ch.sending,
                last_pass_at=ch.last_pass_at,
                detail=ch.detail,
            )
            otel.agent_heartbeats.add(1, {"channel": ch.channel, "state": ch.state})
        conn.commit()
    finally:
        otel.flush()
    return Response(status_code=204)
