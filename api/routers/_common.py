from typing import Annotated

from fastapi import HTTPException, Query

from services import message_reads

Limit = Annotated[int, Query(ge=1, le=200)]


def http_error(exc: Exception) -> HTTPException:
    if isinstance(exc, message_reads.NotFound):
        return HTTPException(404, "not found")
    return HTTPException(422, str(exc))
