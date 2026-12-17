"""Log the authenticated caller on every request.

Cloud Run IAM has already verified the ID token's signature and audience
before the request reached the container. This decodes the payload only to
record who called; it never rejects a request — that is IAM's job, and doing
it twice means two things to keep in sync. Off Cloud Run (K_SERVICE unset)
nothing is installed."""

import base64
import json
import logging
import os
from collections.abc import Mapping

from fastapi import FastAPI, Request

logger = logging.getLogger(__name__)


def bearer_claims(authorization: str | None) -> dict | None:
    """The unverified payload of a bearer JWT, or None when absent or undecodable."""
    if not authorization or not authorization.lower().startswith("bearer "):
        return None
    parts = authorization.split(" ", 1)[1].strip().split(".")
    if len(parts) != 3:
        return None
    try:
        payload = parts[1] + "=" * (-len(parts[1]) % 4)
        claims = json.loads(base64.urlsafe_b64decode(payload))
    except ValueError:  # binascii.Error, JSONDecodeError and UnicodeDecodeError all subclass it
        return None
    return claims if isinstance(claims, dict) else None


def identity_header(headers: Mapping[str, str]) -> str | None:
    """The header that carries the caller's identity token.

    Cloud Run verifies only X-Serverless-Authorization when both headers are
    sent, so that header, when present, is the only one trusted: Authorization
    then reaches the container unverified. Never fall back from it."""
    serverless = headers.get("x-serverless-authorization")
    return serverless if serverless is not None else headers.get("authorization")


def caller_email(authorization: str | None) -> str:
    """The `email` claim of a bearer JWT, or `-` when absent or undecodable."""
    claims = bearer_claims(authorization)
    if claims is None:
        return "-"
    return str(claims.get("email") or claims.get("sub") or "-")


def _route_template(request: Request) -> str:
    """The matched route's declared path, never the raw path (it may hold a handle)."""
    route = request.scope.get("route")
    return getattr(route, "path_format", None) or "unmatched"


def install(app: FastAPI) -> None:
    if not os.environ.get("K_SERVICE"):
        return

    @app.middleware("http")
    async def log_caller(request: Request, call_next):
        response = await call_next(request)
        logger.info(
            "%s %s %s caller=%s",
            request.method,
            _route_template(request),
            response.status_code,
            caller_email(identity_header(request.headers)),
        )
        return response
