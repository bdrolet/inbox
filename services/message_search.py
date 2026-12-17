"""Search stored messages and the classifier's received email by meaning, by
keyword, or both (reciprocal rank fusion).

Never logs the query, a handle or a hit's text.
"""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, Field, field_validator

from models.conversation import Channel, ConversationOut, MessageOut
from repo import conversation_messages, conversation_search, conversations, email_search
from services import handles as handle_rules
from services import message_shape
from services.message_reads import Unprocessable

STORED_CHANNELS = ("imessage", "whatsapp", "linkedin")
RRF_K = 60
CONTEXT = 2


class SearchRequest(BaseModel):
    query: str
    mode: Literal["semantic", "keyword", "hybrid"] = "semantic"
    # Omitted means every channel or everyone; an empty list is refused, so it
    # can never widen a search to everyone's messages.
    channels: list[Channel] | None = Field(default=None, min_length=1)
    handles: list[str] | None = Field(default=None, min_length=1)
    after: AwareDatetime | None = None
    before: AwareDatetime | None = None
    limit: int = Field(default=20, ge=1, le=50)

    @field_validator("query")
    @classmethod
    def _not_blank(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("query is blank")
        return value


class Hit(BaseModel):
    message: MessageOut
    conversation: ConversationOut | None
    matched: Literal["meaning", "keyword", "both"]
    score: float | None
    before: list[MessageOut]
    after: list[MessageOut]


class SearchResponse(BaseModel):
    results: list[Hit]


@dataclass
class _Found:
    source: Literal["stored", "email"]
    row: dict
    score: float | None = None

    @property
    def key(self) -> tuple[str, str]:
        return self.source, str(self.row["id"])

    @property
    def at(self) -> datetime:
        return self.row["occurred_at" if self.source == "stored" else "received_at"]


@dataclass
class _Scope:
    stored_channels: list[str] | None  # None: do not search stored messages
    stored_handles: list[str] | None
    search_email: bool
    senders: list[str] | None


def _scope(req: SearchRequest) -> _Scope:
    wanted = list(req.channels) if req.channels else ["email", *STORED_CHANNELS]
    stored = [c for c in wanted if c != "email"]
    search_email = "email" in wanted
    stored_handles: list[str] | None = None
    senders: list[str] | None = None
    if req.handles:
        try:
            stored_handles = handle_rules.normalize_many(req.handles)
        except ValueError:
            raise Unprocessable("bad handle") from None
        senders = [h.removeprefix("mailto:") for h in stored_handles if h.startswith("mailto:")]
        if not senders:
            search_email = False
    return _Scope(stored or None, stored_handles, search_email, senders)


def _semantic(conn: Any, req: SearchRequest, scope: _Scope, vec: list[float]) -> list[_Found]:
    found: list[_Found] = []
    if scope.stored_channels:
        rows = conversation_search.semantic(
            conn,
            vec,
            channels=scope.stored_channels,
            handles=scope.stored_handles,
            after=req.after,
            before=req.before,
            limit=req.limit,
        )
        found += [_Found("stored", r, float(r["score"])) for r in rows]
    if scope.search_email:
        rows = email_search.semantic(
            conn, vec, senders=scope.senders, after=req.after, before=req.before, limit=req.limit
        )
        found += [_Found("email", r, float(r["score"])) for r in rows]
    found.sort(key=lambda f: (-(f.score or 0.0), f.key))
    return found[: req.limit]


def _keyword(conn: Any, req: SearchRequest, scope: _Scope) -> list[_Found]:
    found: list[_Found] = []
    if scope.stored_channels:
        rows = conversation_search.keyword(
            conn,
            req.query,
            channels=scope.stored_channels,
            handles=scope.stored_handles,
            after=req.after,
            before=req.before,
            limit=req.limit,
        )
        found += [_Found("stored", r) for r in rows]
    if scope.search_email:
        rows = email_search.keyword(
            conn,
            req.query,
            senders=scope.senders,
            after=req.after,
            before=req.before,
            limit=req.limit,
        )
        found += [_Found("email", r) for r in rows]
    found.sort(key=lambda f: f.key)
    found.sort(key=lambda f: f.at, reverse=True)
    return found[: req.limit]


def _hybrid(
    meaning: list[_Found], words: list[_Found], limit: int
) -> list[tuple[_Found, Literal["meaning", "keyword", "both"]]]:
    fused: dict[tuple[str, str], float] = {}
    for ranked in (meaning, words):
        for rank, f in enumerate(ranked, start=1):
            fused[f.key] = fused.get(f.key, 0.0) + 1.0 / (RRF_K + rank)
    by_meaning = {f.key: f for f in meaning}
    by_word = {f.key: f for f in words}
    order = sorted(fused, key=lambda k: (-fused[k], k))[:limit]
    out: list[tuple[_Found, Literal["meaning", "keyword", "both"]]] = []
    for key in order:
        if key in by_meaning and key in by_word:
            out.append((by_meaning[key], "both"))
        elif key in by_meaning:
            out.append((by_meaning[key], "meaning"))
        else:
            out.append((by_word[key], "keyword"))
    return out


def _hit(conn: Any, found: _Found, matched: Literal["meaning", "keyword", "both"]) -> Hit:
    if found.source == "email":
        return Hit(
            message=message_shape.classified_email(found.row),
            conversation=None,
            matched=matched,
            score=found.score,
            before=[],
            after=[],
        )
    conv = conversations.get(conn, str(found.row["conversation_id"]))
    before, after = conversation_messages.around(conn, str(found.row["id"]), CONTEXT)
    return Hit(
        message=message_shape.stored_message(found.row),
        conversation=message_shape.conversation(conv) if conv else None,
        matched=matched,
        score=found.score,
        before=[message_shape.stored_message(r) for r in before],
        after=[message_shape.stored_message(r) for r in after],
    )


def search(
    conn: Any, req: SearchRequest, *, encode: Callable[[str], list[float]]
) -> SearchResponse:
    scope = _scope(req)
    picked: list[tuple[_Found, Literal["meaning", "keyword", "both"]]]
    if req.mode == "keyword":
        picked = [(f, "keyword") for f in _keyword(conn, req, scope)]
    elif req.mode == "semantic":
        picked = [(f, "meaning") for f in _semantic(conn, req, scope, encode(req.query))]
    else:
        meaning = _semantic(conn, req, scope, encode(req.query))
        picked = _hybrid(meaning, _keyword(conn, req, scope), req.limit)
    return SearchResponse(results=[_hit(conn, f, matched) for f, matched in picked])
