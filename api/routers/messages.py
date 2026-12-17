from typing import Annotated, Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import AwareDatetime

from api.access import require_reader
from api.deps import get_db
from models.conversation import Channel, Direction
from services import message_reads
from services.message_reads import MessageDetail, MessageList

router = APIRouter(dependencies=[Depends(require_reader)])

Limit = Annotated[int, Query(ge=1, le=200)]


def _http(exc: Exception) -> HTTPException:
    if isinstance(exc, message_reads.NotFound):
        return HTTPException(404, "not found")
    return HTTPException(422, str(exc))


@router.get("/messages", operation_id="listMessages", response_model=MessageList)
def list_messages(
    handle: Annotated[list[str], Query()] = [],
    channel: Annotated[list[Channel] | None, Query()] = None,
    direction: Direction | None = None,
    after: AwareDatetime | None = None,
    before: str | None = None,
    include_groups: bool = False,
    limit: Limit = 50,
    conn: Any = Depends(get_db),
) -> MessageList:
    try:
        return message_reads.list_messages(
            conn,
            handle=handle,
            channel=channel,
            direction=direction,
            after=after,
            before=before,
            include_groups=include_groups,
            limit=limit,
        )
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise _http(exc) from None


@router.get("/messages/{id}", operation_id="getMessage", response_model=MessageDetail)
def get_message(
    id: str,
    context: Annotated[int, Query(ge=0, le=20)] = 0,
    conn: Any = Depends(get_db),
) -> MessageDetail:
    try:
        return message_reads.get_message(conn, id, context)
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise _http(exc) from None
