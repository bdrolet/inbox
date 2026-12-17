from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from api import model as query_model
from api.access import require_reader
from api.deps import get_db
from api.routers._common import Limit, http_error
from models.conversation import Channel, Direction
from services import message_reads, message_search
from services.message_reads import MessageDetail, MessageList
from services.message_search import SearchRequest, SearchResponse

router = APIRouter(dependencies=[Depends(require_reader)])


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
        raise http_error(exc) from None


@router.post("/messages/search", operation_id="searchMessages", response_model=SearchResponse)
def search_messages(body: SearchRequest, conn: Any = Depends(get_db)) -> SearchResponse:
    try:
        return message_search.search(conn, body, encode=query_model.encode_query)
    except message_reads.Unprocessable as exc:
        raise http_error(exc) from None


@router.get("/messages/{id}", operation_id="getMessage", response_model=MessageDetail)
def get_message(
    id: str,
    context: Annotated[int, Query(ge=0, le=20)] = 0,
    conn: Any = Depends(get_db),
) -> MessageDetail:
    try:
        return message_reads.get_message(conn, id, context)
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise http_error(exc) from None
