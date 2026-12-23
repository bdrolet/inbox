from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query

from api.access import require_reader
from api.deps import get_db
from api.routers._common import http_error
from models.conversation import StoredChannel
from services import handle_counts, message_reads
from services.handle_counts import HandleList

router = APIRouter(dependencies=[Depends(require_reader)])

Channels = Annotated[list[StoredChannel] | None, Query()]


@router.get("/handles", operation_id="listHandles", response_model=HandleList)
def list_handles(
    channel: Channels = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
    conn: Any = Depends(get_db),
) -> HandleList:
    return handle_counts.list_handles(
        conn, handle=None, channel=channel, limit=limit, offset=offset
    )


@router.get("/handles/{handle:path}", operation_id="getHandle", response_model=HandleList)
def get_handle(handle: str, channel: Channels = None, conn: Any = Depends(get_db)) -> HandleList:
    try:
        return handle_counts.list_handles(conn, handle=handle, channel=channel, limit=500, offset=0)
    except message_reads.Unprocessable as exc:
        raise http_error(exc) from None
