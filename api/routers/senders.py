import logging
from datetime import datetime, timezone
from typing import Any

from fastapi import APIRouter, Depends

from api.access import require_reader
from api.deps import get_db
from services import senders
from services.senders import SenderList

logger = logging.getLogger(__name__)

router = APIRouter(dependencies=[Depends(require_reader)])


def email_ok() -> bool:
    """Graph sign-in works. Never raises, never logs more than the exception's class."""
    try:
        from clients.azure import GraphEmailClient

        return bool(GraphEmailClient().authenticate_headless())
    except Exception as exc:
        logger.warning("graph sign-in check failed: %s", type(exc).__name__)
        return False


@router.get("/senders", operation_id="listSenders", response_model=SenderList)
def list_senders(conn: Any = Depends(get_db)) -> SenderList:
    return SenderList(senders=senders.senders(conn, datetime.now(timezone.utc), email_ok=email_ok))
