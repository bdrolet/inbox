from collections.abc import Iterator
from typing import Any

from clients.db import get_conn


def get_db() -> Iterator[Any]:
    """A connection for one request: committed on success, rolled back on
    error, always closed."""
    conn = get_conn()
    try:
        yield conn
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    finally:
        conn.close()
