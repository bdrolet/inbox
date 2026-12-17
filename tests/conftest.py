import os
from pathlib import Path
from urllib.parse import unquote, urlparse

import pytest

# Tests never export telemetry. Importing api.main runs otel.setup_telemetry, and the Graph
# client's load_dotenv (imported through api.routers) would otherwise read a developer's
# .env endpoint; load_dotenv never overrides a variable already set, even to "".
os.environ["GRAFANA_OTLP_ENDPOINT"] = ""

# Imported here, at conftest load and before any test module is collected, because several
# test modules install a fake `clients.db` in sys.modules with setdefault; the fixture needs
# the real wrapper (`_Pg8000Conn`).
import clients.db as _real_clients_db  # noqa: E402

SCHEMA = Path(__file__).parent.parent / "repo" / "schema.sql"

# The classifier's tables, then the unified-messages tables a later task adds.
TRUNCATE_TABLES = [
    "messages",
    "message_embeddings",
    "classifications",
    "tags",
    "conversations",
    "conversation_messages",
    "conversation_message_embeddings",
    "agent_state",
]


def unit_vec(i: int) -> list[float]:
    """384 floats: 1.0 at index i, 0.0 elsewhere."""
    v = [0.0] * 384
    v[i] = 1.0
    return v


def _url() -> str | None:
    return os.environ.get("TEST_DATABASE_URL") or None


def _parts(url: str):
    u = urlparse(url)
    return {
        "host": u.hostname or "localhost",
        "port": u.port or 5432,
        "dbname": (u.path or "/").lstrip("/"),
        "user": unquote(u.username or ""),
        "password": unquote(u.password or ""),
    }


@pytest.fixture(scope="session")
def _schema_applied():
    url = _url()
    if not url:
        pytest.skip("TEST_DATABASE_URL is not set")
    p = _parts(url)
    if not p["dbname"].endswith("_test"):
        pytest.exit(
            f"refusing to run: TEST_DATABASE_URL database {p['dbname']!r} does not end in '_test'",
            returncode=2,
        )
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        conn.execute(SCHEMA.read_text())
    return url


def _truncate(conn) -> None:
    rows = conn.execute(
        "SELECT tablename FROM pg_tables WHERE schemaname = 'public' AND tablename = ANY(%s::text[])",
        (TRUNCATE_TABLES,),
    ).fetchall()
    names = [r["tablename"] for r in rows]
    if names:
        conn.execute("TRUNCATE " + ", ".join(names) + " CASCADE")
    conn.commit()


@pytest.fixture(params=["psycopg", "pg8000"])
def db(request, _schema_applied):
    p = _parts(_schema_applied)
    if request.param == "psycopg":
        import psycopg
        from psycopg.rows import dict_row

        conn = psycopg.connect(_schema_applied, row_factory=dict_row)
    else:
        import pg8000.dbapi

        conn = _real_clients_db._Pg8000Conn(
            pg8000.dbapi.connect(
                host=p["host"],
                port=p["port"],
                database=p["dbname"],
                user=p["user"],
                password=p["password"],
            )
        )
    try:
        _truncate(conn)
        yield conn
    finally:
        try:
            conn.rollback()
        finally:
            conn.close()
