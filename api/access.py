"""Who may read messages, send, and act as the Mac agent.

Three independent lists, each a comma-separated environment variable read on
every call: MESSAGES_READERS, MESSAGES_SENDERS, MESSAGES_AGENTS. Cloud Run IAM
has already verified the token's signature; this decodes the payload (as
api/caller.py does) and fails closed: on Cloud Run anything but a listed
`email` claim is a 403. Off Cloud Run (K_SERVICE unset) nothing is checked."""

import logging
import os
from collections.abc import Callable

from fastapi import HTTPException, Request

from api.caller import bearer_claims

logger = logging.getLogger(__name__)


def _listed(name: str) -> set[str]:
    return {item.strip().lower() for item in os.environ.get(name, "").split(",") if item.strip()}


def _check(request: Request, name: str) -> str:
    if not os.environ.get("K_SERVICE"):
        return "local"
    # Cloud Run checks only X-Serverless-Authorization when both headers are
    # sent, so that header, when present, is the only one trusted: Authorization
    # then reaches the container unverified. Never fall back from it.
    serverless = request.headers.get("x-serverless-authorization")
    header = serverless if serverless is not None else request.headers.get("authorization")
    claims = bearer_claims(header) or {}
    email = claims.get("email")
    if isinstance(email, str) and email.strip().lower() in _listed(name):
        return email.strip().lower()
    route = request.scope.get("route")
    template = getattr(route, "path", None) or "unmatched"
    logger.info("denied list=%s route=%s", name, template)
    raise HTTPException(403, "not allowed")


def _dependency(name: str) -> Callable[[Request], str]:
    def dependency(request: Request) -> str:
        return _check(request, name)

    return dependency


require_reader = _dependency("MESSAGES_READERS")
require_sender = _dependency("MESSAGES_SENDERS")
require_agent = _dependency("MESSAGES_AGENTS")
