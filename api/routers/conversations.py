from typing import Annotated, Any

from fastapi import APIRouter, Depends, Query
from pydantic import AwareDatetime

from api.access import require_reader
from api.deps import get_db
from api.routers._common import Limit, http_error
from models.conversation import Channel, ConversationOut
from services import message_reads
from services.message_reads import ConversationList, MessageList

router = APIRouter(dependencies=[Depends(require_reader)])


@router.get("/conversations", operation_id="listConversations", response_model=ConversationList)
def list_conversations(
    channel: Annotated[list[Channel] | None, Query()] = None,
    handle: str | None = None,
    since: AwareDatetime | None = None,
    before: str | None = None,
    limit: Limit = 50,
    conn: Any = Depends(get_db),
) -> ConversationList:
    try:
        return message_reads.list_conversations(
            conn, channel=channel, handle=handle, since=since, before=before, limit=limit
        )
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise http_error(exc) from None


@router.get("/conversations/{id}", operation_id="getConversation", response_model=ConversationOut)
def get_conversation(id: str, conn: Any = Depends(get_db)) -> ConversationOut:
    try:
        return message_reads.get_conversation(conn, id)
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise http_error(exc) from None


@router.get(
    "/conversations/{id}/messages",
    operation_id="listConversationMessages",
    response_model=MessageList,
)
def list_conversation_messages(
    id: str,
    before: str | None = None,
    limit: Limit = 50,
    conn: Any = Depends(get_db),
) -> MessageList:
    try:
        return message_reads.list_conversation_messages(conn, id, before, limit)
    except (message_reads.NotFound, message_reads.Unprocessable) as exc:
        raise http_error(exc) from None
