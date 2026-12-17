import base64
import uuid
from typing import Literal

_EMAIL = "e_"
_THREAD = "ec_"


def _enc(value: str) -> str:
    return base64.urlsafe_b64encode(value.encode()).decode().rstrip("=")


def _dec(value: str) -> str:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4)).decode()


def encode_email_id(graph_id: str) -> str:
    return _EMAIL + _enc(graph_id)


def encode_email_thread_id(graph_conversation_id: str) -> str:
    return _THREAD + _enc(graph_conversation_id)


def decode(id: str) -> tuple[Literal["stored", "email", "email_thread"], str]:
    try:
        if id.startswith(_THREAD):
            return "email_thread", _dec(id[len(_THREAD) :])
        if id.startswith(_EMAIL):
            return "email", _dec(id[len(_EMAIL) :])
        return "stored", canonical_uuid(id)
    except ValueError as exc:
        raise ValueError("not a message id") from exc


def canonical_uuid(value: str) -> str:
    """The lowercase hyphenated form; any other spelling (braces, `urn:uuid:`,
    no hyphens) is a ValueError, so Postgres never sees one it would refuse."""
    canonical = str(uuid.UUID(value))
    if value.lower() != canonical:
        raise ValueError("not a canonical uuid")
    return canonical
