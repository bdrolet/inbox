"""The query encoder for search: BAAI/bge-small-en-v1.5, loaded on first use and
kept for the process. The image bakes the model in (Dockerfile) and sets
HF_HUB_OFFLINE, so a request never downloads it."""

import threading
from typing import Any

from clients import bge

QUERY_PREFIX = "Represent this sentence for searching relevant passages: "

_model: Any = None
_lock = threading.Lock()


def _loaded() -> Any:
    global _model
    if _model is None:
        with _lock:
            if _model is None:
                _model = bge.load_model()
    return _model


def encode_query(text: str) -> list[float]:
    """384 floats, normalised."""
    return bge.encode(_loaded(), QUERY_PREFIX + text)
