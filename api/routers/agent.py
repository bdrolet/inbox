"""Routes the Mac agent calls. Never in the published schema."""

from typing import Any

from fastapi import APIRouter, Depends, HTTPException

import clients.otel as otel
from api.access import require_agent
from api.deps import get_db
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
