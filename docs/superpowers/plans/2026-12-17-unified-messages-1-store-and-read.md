# Unified Messages, Plan 1: Store and Read — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Inbox can store iMessage, WhatsApp and LinkedIn messages posted by a Mac agent, announce them as events, embed them, and serve them through the common read and search routes, with every new route checked against caller lists.

**Architecture:** New tables beside the classifier's (which are not altered). `inbox-api` gets an ingest route for the agent and the read, search, handle and sender routes; ingest stores rows, then publishes one event per new message to a new `message-events` topic and one embed job to the existing `inbox-messages` topic, which the `inbox-process` function already listens to and which already loads the embedding model. The query is embedded inside `inbox-api` from a model baked into its image.

**Tech Stack:** Python 3.13, FastAPI, Pydantic 2, psycopg 3 (local) and pg8000 through the Cloud SQL connector (production), Postgres 16 + pgvector, Pub/Sub, `sentence-transformers` (`BAAI/bge-small-en-v1.5`), Terraform, Swift (Task 1 only).

**Spec:** `docs/superpowers/specs/2026-12-15-unified-messages-design.md`. Read it before any task.

## The five plans

The spec is five subsystems. Each gets its own plan, written when the one before it has landed, because each builds on interfaces the previous one fixes.

| Plan | Builds | Spec sections |
|---|---|---|
| **1 (this one)** | Tables, ingest, events for stored types, embedding, read and search routes, handles, sender state, caller lists | The message model, Storage, Semantic search, API (messages, conversations, senders, handles, `/agent/ingest`, `/agent/heartbeat`), Events (`message_received`, `message_sent`) |
| 2 | The `sends` queue, `/agent/claim|report|touch`, the sweep, email through the common routes (read, list, keyword search, send, Cloud Task), the generic events for email, `message_send_finished`, the Graph client's 429 handling | Sending, Email through the same API |
| 3 | The Mac agent and the Swift helper: iMessage, WhatsApp, state file, backfill, install script, runbook | The Mac service, Backfill |
| 4 | LinkedIn: reading, extraction, pacing, export backfill | LinkedIn |
| 5 | The `inbox messages` command, the three skills, the two agents, their tests | Claude Code skills, agents and the client command |

What Plan 1 leaves for Plan 2, so nobody builds it here: anything in a `sends` table; `send_id` is a nullable column with no foreign key; `GET /messages` and `GET /messages/{id}` do not reach Graph (a request with `channel=email` or an email id answers 422 `email is not served by this route yet`); keyword search over email covers only the received mail inbox has stored.

## Global Constraints

- The classifier's tables (`messages`, `message_embeddings`, `classifications`, `tags`) are read, never altered or written, by anything in this plan.
- Message text, names, phone numbers, addresses and handles never appear in a log line or a metric label. Labels are channels, directions, kinds, states, fixed reasons and outcome words only. Nothing that builds or publishes an event logs its payload.
- No personal data in the repo. Tests use `Dana Okafor`, `tel:+15555550101`, `dana@example.com`, `linkedin:dana-okafor`, and conversation ids such as `chat-guid-1`.
- Layering: `clients/` I/O only; `repo/` all SQL, takes an open connection, never opens one; `services/` logic, no SQL; `models/` pure types, no imports from other layers; routers hold no logic.
- Every SQL statement must work on both drivers (psycopg 3 and the `_Pg8000Conn` wrapper in `clients/db.py`): `%s` placeholders only, a `::text[]` cast on every array parameter, a `::jsonb` cast on every `Jsonb(...)` parameter, a `::vector` cast on every vector parameter (passed as text from `repo/vectors.py::to_text`), no `executemany`.
- Times are aware UTC, in and out. A naive time in a request is a 422.
- Every published route has an explicit camelCase `operation_id` and typed request and response models. `/agent/...` routes are `include_in_schema=False`.
- The vocabulary: channel `email|imessage|whatsapp|linkedin` (stored: the last three); direction `in|out`; message kind `text|reaction|system`; conversation kind `direct|group`.
- A WhatsApp group is never stored.
- Embedding model `BAAI/bge-small-en-v1.5`, 384 dimensions. Event text limit 10,000 characters.
- Before every commit: `ruff check . && ruff format --check . && mypy clients/ services/ handlers/ models/ repo/ main.py && pytest tests/ -q`.
- Work on branch `feat/unified-messages-store`, cut from `design/unified-messages` so the spec and this plan travel with it. Never commit to `main`. The pull request is opened with the `/pr-open` skill in the last task.

## Review Focus

Each line has its test in the task named.

1. **The agent posts the same batch again after a failed publish.** Nothing is stored twice, messages not yet announced are announced, messages already announced are not announced again. (Task 9)
2. **The same person spelled three ways.** `+1 (555) 555-0101`, `15555550101@s.whatsapp.net` and `tel:+15555550101` in a query or a batch are one handle; `Dana@Example.com` is `mailto:dana@example.com`. (Tasks 5, 11)
3. **Texts that are not ordinary text.** An empty body with an attachment, a reaction, a single emoji and a 50,000-character message are all stored; only non-empty `text` kinds are embedded; the event carries 10,000 characters and `truncated: true`; search does not fail on any of them. (Tasks 8, 9, 10)
4. **Messages arriving out of order**, as after the Mac wakes: a batch older than what is stored never moves `last_message_at` backwards, and a message's embedding context uses only messages that occurred before it. (Tasks 6, 10)
5. **A caller the lists do not name.** On Cloud Run, with a list unset, empty, or the token missing, every new route answers 403; it never falls open. (Task 7)

---

### Task 1: Spike — how macOS attributes the helper's access

Throwaway, and the only task that needs the owner at the Mac (to grant permissions in System Settings and to reboot once). Nothing else in this plan depends on it; it can run at any point. Its result decides Plan 3's design. Nothing from it is committed except the findings file.

**Files:**
- Create (outside the repo, deleted at the end): `~/inbox-helper-spike/helper.swift`, `service.py`, three launchd plists
- Create: `docs/superpowers/specs/2026-12-17-helper-permission-findings.md`

**The helper under test** (`helper.swift`, one file, built with `swiftc -O helper.swift -o inbox-helper-spike`, signed with `codesign -s - --identifier cloud.drolet.inbox.helper-spike inbox-helper-spike`, installed at `~/Library/Application Support/inbox-spike/inbox-helper-spike`):

- `read`: opens `~/Library/Messages/chat.db` read-only with SQLite and prints `{"ok":true,"max_rowid":N}` or `{"ok":false,"error":"<errno text>"}`.
- `count`: runs the AppleScript `tell application "Messages" to count of chats` through `NSAppleScript` and prints the count or the error number. It never sends anything.
- `serve <socket path>`: answers `read` and `count` over a Unix socket (arrangement C).
- `exec <program> <args...>`: runs `read`, then replaces itself with the program (arrangement A).

`service.py` is run by a fresh virtualenv's `python` (created from the Homebrew Python). Before starting, confirm in System Settings that neither Homebrew's `python3` nor Terminal's children hold Full Disk Access through it; if Terminal has Full Disk Access, run nothing from Terminal, only through launchd.

- [ ] **Step 1: Build, sign and install the helper; confirm `read` fails** when started by launchd before any grant (`{"ok":false,...}`), so a pass later means something.

- [ ] **Step 2: Try the three arrangements, each as launchd agent `cloud.drolet.inbox.spike`, one at a time**

| | Arrangement | launchd `ProgramArguments` |
|---|---|---|
| A | The helper is the job's program and starts the service | `inbox-helper-spike exec <venv>/bin/python service.py`; the service then spawns `inbox-helper-spike read` |
| B | The service is the job's program and spawns a helper that disclaims its parent | `<venv>/bin/python service.py`; the helper is spawned through a 20-line launcher using `responsibility_spawnattrs_setdisclaim(&attr, 1)` |
| C | Two jobs; the helper serves a socket | job 1 `inbox-helper-spike serve <socket>`, job 2 the service, which connects |

For each, grant Full Disk Access to `inbox-helper-spike` only, then record for `read` and for `count`:

1. Does it succeed?
2. Which program does System Settings list under Full Disk Access and under Automation → Messages?
3. With the grant removed from the helper, does it fail again? (If it still passes, the access is being charged to something else: record what.)
4. After editing `service.py` and `launchctl kickstart -k`, does it still pass?

- [ ] **Step 3: For the first arrangement that passes all four, in the order A, C, B** (A and C need no private API): reboot, log in, confirm it still passes without a prompt. Then rebuild the helper from unchanged source, re-sign, reinstall, and record whether the grants survive; then change one line, rebuild, and record again.

- [ ] **Step 4: Write the findings file**: the table of results, the arrangement chosen and why, exactly what a rebuild costs, and the one-time grant steps as the owner performed them. If none passes, say so and stop: Plan 3 cannot be written and the owner decides between a Developer ID and approach 2.

- [ ] **Step 5: Clean up and commit the findings**

```bash
launchctl bootout gui/$(id -u)/cloud.drolet.inbox.spike 2>/dev/null
rm -rf ~/inbox-helper-spike "$HOME/Library/Application Support/inbox-spike" ~/Library/LaunchAgents/cloud.drolet.inbox.spike*.plist
git add docs/superpowers/specs/2026-12-17-helper-permission-findings.md
git commit -m "Spike findings: how macOS attributes the helper's access"
```
The owner removes the spike's entries from Full Disk Access and Automation by hand.

---

### Task 2: A test database on both drivers

Inbox has no database tests today and CI has no Postgres. Production runs every statement through pg8000; local runs use psycopg. Every database test in this plan runs on both.

**Files:**
- Create: `tests/conftest.py`, `repo/vectors.py`, `tests/test_db_fixture.py`
- Modify: `requirements-dev.txt` (add `pg8000>=1.31`, `pydantic>=2`), `requirements.txt` (add `pydantic>=2`), `.github/workflows/ci.yml`, `README.md` (how to run the tests)

**Interfaces:**
- Produces: pytest fixture `db` (parametrised `psycopg` and `pg8000`): an open connection with the `conn.execute(sql, params).fetchone()/fetchall()` API and dict rows, schema applied, the new tables and the classifier's four truncated before each test. Skipped when `TEST_DATABASE_URL` is unset. Refuses (fails the session) unless the database name ends in `_test`.
- Produces: `repo/vectors.py::to_text(vec: list[float]) -> str` giving `"[0.5,1.0]"`.
- Produces: `tests/conftest.py::unit_vec(i: int) -> list[float]`: 384 floats, 1.0 at index `i`, else 0.0.

- [ ] **Step 1: Write the failing tests** (`tests/test_db_fixture.py`)

```python
from repo.vectors import to_text
from tests.conftest import unit_vec


def test_to_text():
    assert to_text([0.5, 1.0]) == "[0.5,1.0]"


def test_both_drivers_return_dict_rows(db):
    assert db.execute("SELECT 1 AS one").fetchone() == {"one": 1}


def test_vector_distance_from_text_params(db):
    row = db.execute(
        "SELECT %s::vector <=> %s::vector AS d", (to_text(unit_vec(0)), to_text(unit_vec(1)))
    ).fetchone()
    assert abs(row["d"] - 1.0) < 1e-6


def test_empty_array_param(db):
    assert db.execute("SELECT cardinality(%s::text[]) AS n", ([],)).fetchone() == {"n": 0}
```

- [ ] **Step 2: Run them**: `pytest tests/test_db_fixture.py -q`. Expected: import error for `repo.vectors`.

- [ ] **Step 3: Write `repo/vectors.py` and `tests/conftest.py`.** The `pg8000` variant is `clients.db._Pg8000Conn(pg8000.dbapi.connect(...))` built from the parsed `TEST_DATABASE_URL`, so tests go through the production wrapper. A session fixture applies `repo/schema.sql` once with psycopg (autocommit). The per-test truncate lists tables by name and tolerates ones that do not exist yet (later tasks add them).

- [ ] **Step 4: Add Postgres to CI**: in `ci.yml`, a `services.postgres` with image `pgvector/pgvector:pg16`, `POSTGRES_PASSWORD: postgres`, `POSTGRES_DB: inbox_test`, port 5432, a `pg_isready` health check, and `TEST_DATABASE_URL: postgresql://postgres:postgres@localhost:5432/inbox_test` on the test step. README gets the same image as a one-line `docker run` on port 54329.

- [ ] **Step 5: Run** `TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:54329/inbox_test pytest tests/test_db_fixture.py -q`. Expected: 7 passed (one plain, three on each driver). Without the variable: 1 passed, 6 skipped.

- [ ] **Step 6: Commit** `git commit -m "Test database fixture on psycopg and pg8000; Postgres in CI"`

---

### Task 3: Schema

**Files:**
- Modify: `repo/schema.sql` (append)
- Test: `tests/test_schema_messages.py`

**Interfaces:**
- Produces: tables `conversations`, `conversation_messages`, `conversation_message_embeddings`, `agent_state`, exactly as below.

- [ ] **Step 1: Write the failing tests**

```python
import pytest


def _conv(db, channel="imessage", external_id="chat-guid-1", kind="direct"):
    return db.execute(
        "INSERT INTO conversations (channel, external_id, kind) VALUES (%s, %s, %s) RETURNING id",
        (channel, external_id, kind),
    ).fetchone()["id"]


def test_conversation_unique_per_channel(db):
    _conv(db)
    _conv(db, channel="whatsapp")  # same external id, other channel: fine
    with pytest.raises(Exception):
        _conv(db)


def test_whatsapp_group_is_refused(db):
    with pytest.raises(Exception):
        _conv(db, channel="whatsapp", kind="group")


def test_email_is_not_a_stored_channel(db):
    with pytest.raises(Exception):
        _conv(db, channel="email")


def test_message_unique_per_channel_and_searchable(db):
    cid = _conv(db)
    sql = """INSERT INTO conversation_messages
             (conversation_id, channel, external_id, direction, sender, text, occurred_at)
             VALUES (%s, 'imessage', 'msg-1', 'in', 'tel:+15555550101', %s, now())"""
    db.execute(sql, (cid, "the lease renewal is due"))
    row = db.execute(
        "SELECT kind, has_attachments, backfill, announced_at, send_id FROM conversation_messages"
    ).fetchone()
    assert row == {"kind": "text", "has_attachments": False, "backfill": False,
                   "announced_at": None, "send_id": None}
    hit = db.execute(
        "SELECT count(*) AS n FROM conversation_messages "
        "WHERE tsv @@ websearch_to_tsquery('simple', %s)", ("lease",)
    ).fetchone()
    assert hit["n"] == 1
    with pytest.raises(Exception):
        db.execute(sql, (cid, "again"))


def test_schema_applies_twice(db):
    from pathlib import Path
    import psycopg, os
    with psycopg.connect(os.environ["TEST_DATABASE_URL"], autocommit=True) as c:
        c.execute(Path("repo/schema.sql").read_text())
```

- [ ] **Step 2: Run**: `pytest tests/test_schema_messages.py -q`. Expected: fails, relation `conversations` does not exist.

- [ ] **Step 3: Append to `repo/schema.sql`**

```sql
-- Unified messages (docs/superpowers/specs/2026-12-15-unified-messages-design.md).
-- iMessage, WhatsApp and LinkedIn only; email stays in Outlook and in the
-- classifier's tables above, which nothing below touches.

CREATE TABLE IF NOT EXISTS conversations (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    channel         TEXT        NOT NULL CHECK (channel IN ('imessage', 'whatsapp', 'linkedin')),
    external_id     TEXT        NOT NULL,
    kind            TEXT        NOT NULL DEFAULT 'direct' CHECK (kind IN ('direct', 'group')),
    name            TEXT,
    participants    TEXT[]      NOT NULL DEFAULT '{}',
    last_message_at TIMESTAMPTZ,
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    UNIQUE (channel, external_id),
    CHECK (kind = 'direct' OR channel = 'imessage')
);
CREATE INDEX IF NOT EXISTS conversations_participants ON conversations USING gin (participants);
CREATE INDEX IF NOT EXISTS conversations_last ON conversations (last_message_at DESC);

CREATE TABLE IF NOT EXISTS conversation_messages (
    id              UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    conversation_id UUID        NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    channel         TEXT        NOT NULL CHECK (channel IN ('imessage', 'whatsapp', 'linkedin')),
    external_id     TEXT        NOT NULL,
    direction       TEXT        NOT NULL CHECK (direction IN ('in', 'out')),
    sender          TEXT        NOT NULL,
    text            TEXT        NOT NULL DEFAULT '',
    occurred_at     TIMESTAMPTZ NOT NULL,
    kind            TEXT        NOT NULL DEFAULT 'text' CHECK (kind IN ('text', 'reaction', 'system')),
    has_attachments BOOLEAN     NOT NULL DEFAULT false,
    send_id         UUID,                 -- the send it came from; Plan 2 adds the table
    details         JSONB       NOT NULL DEFAULT '{}',
    raw             JSONB       NOT NULL DEFAULT '{}',  -- non-text metadata only
    backfill        BOOLEAN     NOT NULL DEFAULT false, -- true: never announced
    announced_at    TIMESTAMPTZ,          -- when its event was published
    created_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    tsv             tsvector GENERATED ALWAYS AS (to_tsvector('simple', text)) STORED,
    UNIQUE (channel, external_id)
);
CREATE INDEX IF NOT EXISTS conversation_messages_thread
    ON conversation_messages (conversation_id, occurred_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS conversation_messages_time
    ON conversation_messages (occurred_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS conversation_messages_tsv ON conversation_messages USING gin (tsv);

CREATE TABLE IF NOT EXISTS conversation_message_embeddings (
    message_id UUID PRIMARY KEY REFERENCES conversation_messages(id) ON DELETE CASCADE,
    embedding  vector(384) NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS conversation_message_embeddings_hnsw
    ON conversation_message_embeddings USING hnsw (embedding vector_cosine_ops);

CREATE TABLE IF NOT EXISTS agent_state (
    channel      TEXT PRIMARY KEY CHECK (channel IN ('imessage', 'whatsapp', 'linkedin')),
    state        TEXT        NOT NULL CHECK (state IN ('ok', 'paused', 'down')),
    reason       TEXT,
    sending      BOOLEAN     NOT NULL DEFAULT false,
    last_pass_at TIMESTAMPTZ,
    detail       JSONB       NOT NULL DEFAULT '{}',
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT now()
);
```

- [ ] **Step 4: Run** the file again. Expected: all pass on both drivers. Add the four table names to the conftest truncate list.

- [ ] **Step 5: Commit** `git commit -m "Schema for conversations, their messages, embeddings and agent state"`

---

### Task 4: The message model, ids and row shaping

**Files:**
- Create: `models/conversation.py`, `services/message_ids.py`, `services/message_shape.py`, `services/cursors.py`
- Test: `tests/test_message_model.py`

**Interfaces:**
- Produces, in `models/conversation.py` (Pydantic, imports nothing from other layers):
  - `Channel = Literal["email", "imessage", "whatsapp", "linkedin"]`, `StoredChannel = Literal["imessage", "whatsapp", "linkedin"]`, `Direction = Literal["in", "out"]`, `MessageKind = Literal["text", "reaction", "system"]`, `ConversationKind = Literal["direct", "group"]`
  - `IMessageDetails(service: Literal["iMessage","SMS","RCS"] | None = None, delivered_at: AwareDatetime | None = None, read_at: AwareDatetime | None = None, edited: bool = False)`; `WhatsAppDetails()`; `LinkedInDetails(subject: str | None = None)`; `EmailDetails(subject: str = "", to: list[str] = [], cc: list[str] = [], mailbox: str = "me", category: str | None = None, importance: str | None = None, is_meeting_message: bool = False, web_link: str | None = None, graph_message_id: str, graph_conversation_id: str | None = None, partial: bool = False)`. All ignore unknown keys.
  - `MessageBase(id: str, conversation_id: str | None, direction: Direction, sender: str, text: str, occurred_at: AwareDatetime, external_id: str, kind: MessageKind, has_attachments: bool, send_id: str | None = None)`
  - `IMessageMessage(MessageBase)` with `channel: Literal["imessage"]` and `imessage: IMessageDetails`; likewise `WhatsAppMessage` (`whatsapp`), `LinkedInMessage` (`linkedin`), `EmailMessage` (`email`).
  - `MessageOut = Annotated[IMessageMessage | WhatsAppMessage | LinkedInMessage | EmailMessage, Field(discriminator="channel")]`
  - `ConversationOut(id: str, channel: Channel, kind: ConversationKind, name: str | None, participants: list[str], last_message_at: AwareDatetime | None, message_count: int)`
  - `DETAILS: dict[str, type[BaseModel]]` mapping each stored channel to its details model.
- Produces, in `services/message_ids.py`: `encode_email_id(graph_id: str) -> str` (`"e_" +` URL-safe base64 without padding); `encode_email_thread_id(graph_conversation_id: str) -> str` (`"ec_" + ...`); `decode(id: str) -> tuple[Literal["stored", "email", "email_thread"], str]`, raising `ValueError` for anything that is not one of those prefixes or a UUID.
- Produces, in `services/message_shape.py`: `stored_message(row: dict) -> IMessageMessage | WhatsAppMessage | LinkedInMessage` (a `conversation_messages` row); `conversation(row: dict) -> ConversationOut` (a `conversations` row plus `message_count`); `classified_email(row: dict) -> EmailMessage` (a classifier `messages` row plus `category`, `importance`: `direction` `in`, `sender` `mailto:<lowercased sender>`, `text` the body, `occurred_at` `received_at`, `conversation_id` None, `email.graph_message_id` the row's `external_id`, `email.partial` True because recipients are not stored).
- Produces, in `services/cursors.py`: `make(occurred_at: datetime, id: str) -> str` (`"<iso>~<id>"`); `parse(value: str) -> tuple[datetime, str | None]` accepting a cursor or a bare ISO time, raising `ValueError` on a naive or unreadable time.

- [ ] **Step 1: Write the failing tests**

```python
from datetime import datetime, timezone

import pytest
from pydantic import TypeAdapter

from models.conversation import EmailMessage, IMessageMessage, MessageOut
from services import cursors, message_ids, message_shape

T = datetime(2026, 12, 1, 18, 30, tzinfo=timezone.utc)


def test_email_id_round_trips_and_is_url_safe():
    graph_id = "AAMkAD/abc+def=="
    out = message_ids.encode_email_id(graph_id)
    assert out.startswith("e_") and not set("/+=") & set(out)
    assert message_ids.decode(out) == ("email", graph_id)


def test_decode_kinds():
    uid = "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"
    assert message_ids.decode(uid) == ("stored", uid)
    assert message_ids.decode(message_ids.encode_email_thread_id("conv=1"))[0] == "email_thread"
    with pytest.raises(ValueError):
        message_ids.decode("not-an-id")


def test_stored_row_becomes_its_channels_type():
    row = {"id": "0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f", "conversation_id": "c1", "channel": "imessage",
           "external_id": "msg-1", "direction": "in", "sender": "tel:+15555550101", "text": "hi",
           "occurred_at": T, "kind": "text", "has_attachments": False, "send_id": None,
           "details": {"service": "SMS", "future_key": 1}}
    msg = message_shape.stored_message(row)
    assert isinstance(msg, IMessageMessage) and msg.imessage.service == "SMS"
    dumped = TypeAdapter(MessageOut).dump_python(msg, mode="json")
    assert dumped["channel"] == "imessage" and "whatsapp" not in dumped


def test_classified_email_row():
    row = {"id": "u1", "external_id": "AAMk/1=", "sender": "Dana@Example.com", "subject": "Lease",
           "body": "see attached", "received_at": T, "category": "respond", "importance": "P1"}
    msg = message_shape.classified_email(row)
    assert isinstance(msg, EmailMessage)
    assert msg.sender == "mailto:dana@example.com" and msg.id == message_ids.encode_email_id("AAMk/1=")
    assert msg.email.subject == "Lease" and msg.email.category == "respond" and msg.email.partial


def test_cursor_round_trip_and_bare_time():
    assert cursors.parse(cursors.make(T, "abc")) == (T, "abc")
    assert cursors.parse("2026-12-01T18:30:00Z") == (T, None)
    with pytest.raises(ValueError):
        cursors.parse("2026-12-01T18:30:00")
```

- [ ] **Step 2: Run**: `pytest tests/test_message_model.py -q`. Expected: import errors.
- [ ] **Step 3: Write the four modules** to the interfaces above.
- [ ] **Step 4: Run** again. Expected: 5 passed.
- [ ] **Step 5: Commit** `git commit -m "Message model: one type per channel, opaque ids, cursors"`

---

### Task 5: Handles

**Files:**
- Create: `services/handles.py`
- Test: `tests/test_handles.py`

**Interfaces:**
- Produces: `ME = "me"` (the sender of every outbound message; call: the agent does not know which of the owner's numbers a chat used); `normalize(raw: str) -> str`; `normalize_many(raw: list[str]) -> list[str]` (normalised, de-duplicated, order kept). `ValueError("bad handle")` for an empty or whitespace value.
- Rules, in order: already `tel:`/`mailto:`/`linkedin:`/`whatsapp:` → re-normalise the part after the prefix; `me` → `me`; a LinkedIn profile URL (`linkedin.com/in/<slug>`) → `linkedin:<slug>` lowercased; `<digits>@s.whatsapp.net` → the phone rule; `<n>@lid` → `whatsapp:<n>`; contains `@` → `mailto:` lowercased; otherwise a phone: strip everything but digits and a leading `+`; with `+` keep the digits; 10 digits → `+1` (country code from `INBOX_DEFAULT_COUNTRY_CODE`, default `1`); 11 digits starting with that code → `+`; fewer than 7 digits (a short code) → `tel:<digits>` with no `+`; anything left with no digits → `ValueError`.

- [ ] **Step 1: Write the failing test**

```python
import pytest

from services.handles import normalize, normalize_many

CASES = [
    ("+1 (555) 555-0101", "tel:+15555550101"),
    ("5555550101", "tel:+15555550101"),
    ("15555550101", "tel:+15555550101"),
    ("15555550101@s.whatsapp.net", "tel:+15555550101"),
    ("tel:+15555550101", "tel:+15555550101"),
    ("+44 20 7946 0958", "tel:+442079460958"),
    ("72345", "tel:72345"),
    ("123456789012@lid", "whatsapp:123456789012"),
    ("Dana@Example.com", "mailto:dana@example.com"),
    ("mailto:Dana@Example.com", "mailto:dana@example.com"),
    ("https://www.linkedin.com/in/Dana-Okafor/", "linkedin:dana-okafor"),
    ("linkedin:dana-okafor", "linkedin:dana-okafor"),
    ("me", "me"),
]


@pytest.mark.parametrize("raw,expected", CASES)
def test_normalize(raw, expected):
    assert normalize(raw) == expected


@pytest.mark.parametrize("raw", ["", "   ", "tel:", "hello there"])
def test_bad_handle(raw):
    with pytest.raises(ValueError):
        normalize(raw)


def test_many_dedupes_in_order():
    assert normalize_many(["5555550101", "dana@example.com", "+15555550101"]) == [
        "tel:+15555550101", "mailto:dana@example.com"]
```

- [ ] **Step 2: Run**: fails on import. **Step 3: Implement.** **Step 4: Run**: 18 passed.
- [ ] **Step 5: Commit** `git commit -m "Handles: one spelling for a phone, an address, a LinkedIn profile"`

---

### Task 6: Repo — conversations and messages

**Files:**
- Create: `repo/conversations.py`, `repo/conversation_messages.py`
- Test: `tests/test_repo_conversations.py`, `tests/factories.py`

**Interfaces:**
- Produces, `repo/conversations.py`:
  - `upsert(conn, *, channel: str, external_id: str, kind: str, name: str | None, participants: list[str]) -> str`: the id; on conflict updates `name` and `participants`.
  - `touch_last_message(conn, conversation_id: str, occurred_at: datetime) -> None`: `GREATEST`, never backwards.
  - `get(conn, conversation_id: str) -> dict | None` and `list_(conn, *, channels: list[str] | None, handle: str | None, since: datetime | None, before: tuple[datetime, str | None] | None, limit: int) -> list[dict]`, both with `message_count`, newest `last_message_at` first.
- Produces, `repo/conversation_messages.py`:
  - `Upsert = NamedTuple("Upsert", [("id", str), ("inserted", bool), ("text_changed", bool)])`
  - `upsert(conn, *, conversation_id, channel, external_id, direction, sender, text, occurred_at, kind, has_attachments, details: dict, raw: dict, backfill: bool) -> Upsert`. On conflict `(channel, external_id)`: update `text`, `details`, `raw`, `has_attachments` (an edit or unsend seen again), leave `backfill`, `announced_at`, `occurred_at` and `direction` alone.
  - `get(conn, message_id: str) -> dict | None`
  - `around(conn, message_id: str, n: int) -> tuple[list[dict], list[dict]]`: the `n` before and after in the same conversation, each oldest first.
  - `for_handles(conn, *, handles: list[str], channels: list[str] | None, direction: str | None, after: datetime | None, before: tuple[datetime, str | None] | None, include_groups: bool, limit: int) -> list[dict]`: messages of conversations whose `participants` overlap `handles`, direct only unless `include_groups`; newest first by `(occurred_at, id)`.
  - `for_conversation(conn, conversation_id: str, *, before, limit: int) -> list[dict]`
  - `unannounced(conn, ids: list[str]) -> list[dict]`: of `ids`, rows with `announced_at IS NULL AND NOT backfill`, each with `conversation_kind` and `participants`, oldest first.
  - `mark_announced(conn, message_id: str) -> None`
  - `needing_embedding(conn, ids: list[str]) -> list[str]`: of `ids`, `kind = 'text'`, `text <> ''`, no embedding row.
  - `preceding(conn, message_id: str, *, limit: int = 3, within_minutes: int = 30) -> list[dict]`: `text`-kind, non-empty messages of the same conversation that occurred strictly before it and within the window, oldest first.
  - `handle_counts(conn, *, handle: str | None, channels: list[str] | None, limit: int, offset: int) -> list[dict]`: per `(handle, channel)` over direct conversations: `messages_in`, `messages_out`, `first_message_at`, `last_message_at`; newest `last_message_at` first.
- Produces, `tests/factories.py`: `conversation(db, **over) -> str` and `message(db, conversation_id, **over) -> str` with invented defaults (channel `imessage`, participant `tel:+15555550101`, direction `in`, `occurred_at` required), calling the repo functions above.

- [ ] **Step 1: Write the failing tests** (`tests/test_repo_conversations.py`), one per behaviour, each asserting the exact rows:
  - `test_upsert_conversation_is_idempotent_and_updates_name`: two calls, same id, one row, second name wins.
  - `test_last_message_never_moves_backwards`: touch with 18:00 then 09:00 → `last_message_at` is 18:00.
  - `test_message_upsert_reports_inserted_then_text_changed`: first `Upsert(inserted=True, text_changed=False)`; same again `(False, False)`; new text `(False, True)` and the stored text is the new one; `announced_at` set by `mark_announced` survives the update.
  - `test_for_handles_direct_only_by_default`: a direct and a group conversation both containing `tel:+15555550101`; default returns the direct one's messages only, `include_groups=True` both; `direction="out"` narrows; newest first.
  - `test_for_handles_pages_by_cursor`: five messages, two at the same `occurred_at`; `limit=2` three times with `before=(last.occurred_at, last.id)` returns all five once each.
  - `test_around`: message 3 of 5 with `n=2` → `([1, 2], [4, 5])`.
  - `test_unannounced_skips_backfill_and_announced`.
  - `test_needing_embedding_skips_reactions_and_empty_text`.
  - `test_preceding_uses_only_earlier_messages_within_30_minutes`: messages at 17:00, 17:50, 17:55, 18:00 (the subject), 18:01 → the 17:50 and 17:55 ones, oldest first; with five in the window, the latest three.
  - `test_handle_counts`: 2 in and 1 out with Dana on iMessage, 1 in on WhatsApp → two rows with those counts and the right first and last times; group messages not counted.

- [ ] **Step 2: Run**: `pytest tests/test_repo_conversations.py -q`. Expected: import errors.
- [ ] **Step 3: Write both repo modules.** The cursor comparison is `(occurred_at, id) < (%s, %s::uuid)`; with a bare time, `occurred_at < %s`. `handle_counts` unnests `participants`.
- [ ] **Step 4: Run**. Expected: every test passes on both drivers.
- [ ] **Step 5: Commit** `git commit -m "Repo: conversations and their messages"`

---

### Task 7: Caller lists

**Files:**
- Create: `api/access.py`
- Test: `tests/test_access.py`

**Interfaces:**
- Consumes: `api/caller.py::caller_email(authorization: str | None) -> str`.
- Produces: FastAPI dependencies `require_reader`, `require_sender`, `require_agent`, each `(request: Request) -> str` returning the caller's email. Lists are the comma-separated environment variables `MESSAGES_READERS`, `MESSAGES_SENDERS`, `MESSAGES_AGENTS`, compared lowercased and stripped, read on every call.
- Off Cloud Run (`K_SERVICE` unset) nothing is checked and the caller is `"local"`, as `api/caller.py::install` already behaves. On Cloud Run a caller not on the list, a missing or undecodable token, or an unset or empty list is `HTTPException(403, "not allowed")`. The log line is the list's name and the route template, never the caller's address beyond what `api/caller.py` already logs.

- [ ] **Step 1: Write the failing tests**: build a small `FastAPI()` with one route per dependency and use the `_jwt` helper pattern from `tests/test_caller.py`.

```python
@pytest.mark.parametrize("readers,token_email,status", [
    ("dana@example.com", "dana@example.com", 200),
    (" Dana@Example.com , x@example.com", "dana@example.com", 200),
    ("x@example.com", "dana@example.com", 403),
    ("", "dana@example.com", 403),
    (None, "dana@example.com", 403),          # variable unset
    ("dana@example.com", None, 403),          # no Authorization header
])
def test_reader_list_on_cloud_run(monkeypatch, readers, token_email, status): ...


def test_lists_are_independent(monkeypatch):
    # on MESSAGES_READERS only: /read 200, /send 403, /agent 403


def test_off_cloud_run_everything_is_allowed(monkeypatch):
    # K_SERVICE unset, no lists: all three 200
```

- [ ] **Step 2: Run**: fails on import. **Step 3: Implement.** **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `git commit -m "Caller lists: who may read, send and act as the agent"`

---

### Task 8: Message events

**Files:**
- Modify: `clients/pubsub.py` (attributes), `clients/otel.py` (one counter)
- Create: `services/message_events.py`
- Test: `tests/test_message_events.py`

**Interfaces:**
- Produces: `clients/pubsub.py::publish(topic: str, event: dict, attributes: dict[str, str] | None = None) -> None`; attributes are merged with the trace carrier. Existing callers are unchanged.
- Produces: `clients/otel.py::message_events_published` counter `inbox.message_events.published`, labels `event`, `channel`, `outcome` (`ok|error`).
- Produces, `services/message_events.py`: `TOPIC = "message-events"`, `TEXT_LIMIT = 10_000`; `build(row: dict) -> dict` from an `unannounced` row (it has `conversation_kind` and `participants`); `publish(event: dict) -> None`, which publishes with attributes `{"event": ..., "channel": ...}`, counts, re-raises on failure, and logs only the event name and `message_id`.
- The payload, exactly: `event` (`message_received` for `in`, `message_sent` for `out`), `message_id`, `channel`, `kind`, `conversation_id`, `conversation_kind`, `handle`, `occurred_at` (ISO with `T`), `text`, `truncated`, `send_id`. `handle` is the sender for `in`; for `out` it is the one participant of a direct conversation and `None` for a group.

- [ ] **Step 1: Write the failing tests**

```python
def test_received_payload_is_exact():
    assert message_events.build(_row(direction="in")) == {
        "event": "message_received", "message_id": "m1", "channel": "imessage", "kind": "text",
        "conversation_id": "c1", "conversation_kind": "direct", "handle": "tel:+15555550101",
        "occurred_at": "2026-12-01T18:30:00+00:00", "text": "hi", "truncated": False, "send_id": None}


def test_sent_handle_is_the_recipient_and_none_for_a_group():
    assert message_events.build(_row(direction="out", sender="me"))["handle"] == "tel:+15555550101"
    group = _row(direction="out", sender="me", conversation_kind="group",
                 participants=["tel:+15555550101", "tel:+15555550102"])
    assert message_events.build(group)["handle"] is None


def test_long_text_is_cut_and_flagged():
    event = message_events.build(_row(text="x" * 50_000))
    assert len(event["text"]) == 10_000 and event["truncated"] is True


def test_reaction_and_empty_text_are_published_as_they_are():
    assert message_events.build(_row(kind="reaction", text="👍"))["kind"] == "reaction"
    assert message_events.build(_row(text=""))["text"] == ""


def test_publish_sets_attributes_and_never_logs_text(monkeypatch, caplog):
    # fake clients.pubsub.publish records (topic, event, attributes)
    # assert topic == "message-events", attributes == {"event": "message_received", "channel": "imessage"}
    # assert "hi" not in caplog.text and "tel:" not in caplog.text


def test_publish_failure_raises(monkeypatch):
    # fake publish raises RuntimeError -> message_events.publish raises
```

- [ ] **Step 2: Run**: fails. **Step 3: Implement.** **Step 4: Run** this file and `tests/test_email_events.py` (unchanged callers): pass.
- [ ] **Step 5: Commit** `git commit -m "message_received and message_sent events for stored messages"`

---

### Task 9: Ingest

**Files:**
- Create: `services/message_ingest.py`, `api/deps.py`, `api/routers/agent.py`
- Modify: `api/main.py` (include the router; `otel.setup_telemetry("inbox-api")`), `clients/otel.py` (`messages_ingested`: `inbox.messages.ingested`, labels `channel`, `direction`, `outcome` `stored|updated|duplicate`)
- Test: `tests/test_message_ingest.py`, `tests/test_agent_router.py`

**Interfaces:**
- Consumes: Tasks 4 to 8.
- Produces, `api/deps.py`: `get_db()`, a generator dependency yielding `clients.db.get_conn()`, committing on success, rolling back on error, always closing. Tests replace it with `app.dependency_overrides[get_db]` yielding the `db` fixture.
- Produces, `services/message_ingest.py`:
  - request models `ConversationIn(external_id: str, kind: ConversationKind = "direct", name: str | None = None, participants: list[str])`, `MessageIn(conversation_external_id: str, external_id: str, direction: Direction, sender: str | None = None, text: str = "", occurred_at: AwareDatetime, kind: MessageKind = "text", has_attachments: bool = False, details: dict = {}, raw: dict = {})`, `IngestBatch(channel: StoredChannel, backfill: bool = False, conversations: list[ConversationIn], messages: list[MessageIn])` with at most 500 messages and 500 conversations;
  - `IngestResult(stored: int, updated: int, duplicates: int)`;
  - `class Rejected(ValueError)` and `class PublishFailed(RuntimeError)`;
  - `EMBED_TOPIC = "inbox-messages"`, `EMBED_BATCH = 100`;
  - `ingest(conn, batch: IngestBatch, *, publish_event: Callable[[dict], None] = message_events.publish, publish_embed: Callable[[list[str]], None] = request_embedding) -> IngestResult`;
  - `request_embedding(ids: list[str]) -> None`: `pubsub.publish(EMBED_TOPIC, {"message_ids": ids}, attributes={"job": "embed"})`.
- Produces: `POST /agent/ingest` (`require_agent`, `include_in_schema=False`): 200 with `IngestResult`; `Rejected` → 422 with its message; `PublishFailed` → 503 `{"detail": "publish failed"}`.

**What `ingest` does, in this order:**
1. Validate the whole batch before writing anything; `Rejected` for: a WhatsApp conversation of kind `group`; a message whose `conversation_external_id` is not in `conversations`; an `in` message with no `sender`; a `raw` larger than 4,096 bytes of JSON; a `details` the channel's model refuses.
2. Upsert each conversation with `handles.normalize_many(participants)`.
3. Upsert each message: sender `handles.ME` for `out`, else normalised; `details` dumped from the channel's model; then `touch_last_message`.
4. Commit.
5. Ask for embeddings: `needing_embedding(batch ids)` plus the ids whose text changed (delete their old embedding first), in groups of `EMBED_BATCH`.
6. Unless `batch.backfill`: for each `unannounced(batch ids)` row, `publish_event(build(row))` then `mark_announced`. Commit what was marked in a `finally`.
7. Any exception from step 5 or 6 becomes `PublishFailed`. The rows stay stored; the agent posts the batch again, and steps 5 and 6 pick up exactly what is still owed.

- [ ] **Step 1: Write the failing service tests** (`tests/test_message_ingest.py`; `events` and `embeds` are lists the fake publishers append to)

```python
def test_stores_normalises_announces_and_requests_embedding(db):
    result = ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert result == IngestResult(stored=2, updated=0, duplicates=0)
    conv = db.execute("SELECT * FROM conversations").fetchone()
    assert conv["participants"] == ["tel:+15555550101"]          # posted as "+1 (555) 555-0101"
    rows = db.execute("SELECT direction, sender FROM conversation_messages ORDER BY occurred_at").fetchall()
    assert rows == [{"direction": "in", "sender": "tel:+15555550101"}, {"direction": "out", "sender": "me"}]
    assert [e["event"] for e in events] == ["message_received", "message_sent"]
    assert len(embeds) == 1 and len(embeds[0]) == 2


def test_same_batch_twice_stores_and_announces_once(db):
    ingest(db, _batch(), ...); ingest(db, _batch(), ...)
    assert count(db) == 2 and len(events) == 2 and len(embeds) == 1
    # second result == IngestResult(stored=0, updated=0, duplicates=2)


def test_failed_publish_is_repaired_by_the_repeat(db):
    # publish_event raises on its 2nd call
    with pytest.raises(PublishFailed):
        ingest(db, _batch(), publish_event=flaky, publish_embed=embeds.append)
    assert count(db) == 2                                   # rows are kept
    ingest(db, _batch(), publish_event=events.append, publish_embed=embeds.append)
    assert [e["message_id"] for e in events] == [second_id]  # only the one still owed


def test_backfill_embeds_but_never_announces_even_when_posted_live_later(db):
    ingest(db, _batch(backfill=True), ...); ingest(db, _batch(), ...)
    assert events == [] and len(embeds) == 1


def test_whatsapp_group_rejects_the_whole_batch(db):
    with pytest.raises(Rejected):
        ingest(db, _batch(channel="whatsapp", kind="group"), ...)
    assert count(db) == 0


def test_odd_texts_are_stored_and_only_text_is_embedded(db):
    # messages: text "" with has_attachments, kind reaction "👍", text "🙂", text "x" * 50_000
    assert count(db) == 4 and len(events) == 4
    assert len(embeds[0]) == 2                              # the emoji and the long one
    assert [e["truncated"] for e in events] == [False, False, False, True]


def test_edited_text_updates_the_row_and_reembeds_without_reannouncing(db):
    # second batch has the same external_id with new text
    # -> IngestResult(stored=0, updated=1, duplicates=0), no new event, a second embed request,
    #    and no row left in conversation_message_embeddings for it


def test_older_batch_does_not_move_last_message_at_backwards(db): ...
def test_unknown_conversation_reference_and_oversized_raw_are_rejected(db): ...
```

- [ ] **Step 2: Run**: fails on import.
- [ ] **Step 3: Write `services/message_ingest.py`.**
- [ ] **Step 4: Run**: passes on both drivers.
- [ ] **Step 5: Write the failing router tests** (`tests/test_agent_router.py`, `TestClient(app)` with `get_db` overridden and the two publishers monkeypatched): 200 with the counts; 503 `{"detail": "publish failed"}` when the event publisher raises; 422 for a naive `occurred_at`, for 501 messages and for a WhatsApp group; with `K_SERVICE` set and the caller absent from `MESSAGES_AGENTS`, 403 and nothing stored; `/agent/ingest` absent from `app.openapi()["paths"]`.
- [ ] **Step 6: Write `api/deps.py` and `api/routers/agent.py`, include the router.** The route calls `otel.flush()` before returning (the API scales to zero and has no background export).
- [ ] **Step 7: Run** the whole suite. Expected: pass.
- [ ] **Step 8: Commit** `git commit -m "Ingest: store, announce and queue for embedding, safely repeatable"`

---

### Task 10: Embedding the stored messages

**Files:**
- Create: `repo/conversation_embeddings.py`, `services/message_embedding.py`, `handlers/embed.py`
- Modify: `main.py` (route `job=embed`), `clients/otel.py` (`messages_embedded` counter `inbox.messages.embedded` label `channel`; `embed_lag` histogram `inbox.messages.embed_lag`, seconds)
- Test: `tests/test_message_embedding.py`, `tests/test_main_embed_route.py`

**Interfaces:**
- Produces, `repo/conversation_embeddings.py`: `store(conn, message_id: str, vec: list[float]) -> None` (upsert); `delete(conn, message_id: str) -> None`.
- Produces, `services/message_embedding.py`: `OWN_LIMIT = 1500`, `CONTEXT_LIMIT = 500`; `text_for(row: dict, preceding: list[dict]) -> str`; `embed(conn, ids: list[str], model) -> int` (how many were embedded; unknown ids, reactions and empty texts are skipped; one `model.encode(list_of_texts, normalize_embeddings=True, batch_size=32)` call).
- Produces, `handlers/embed.py::run(payload: dict, model) -> None`: opens a connection, embeds `payload["message_ids"]` (at most 100; a longer or malformed payload is logged by count and dropped, not retried), commits, records the two metrics.
- `main.py::process`: when the Pub/Sub attribute `job` is `embed`, call `handlers.embed.run(payload, _get_model())`; otherwise exactly today's routing.

`text_for` builds one line per message, context first, then the message itself: `me: <text>` for `out`, `them: <text>` for `in`, joined by newlines; context lines cut at `CONTEXT_LIMIT`, the message's own at `OWN_LIMIT`.

- [ ] **Step 1: Write the failing tests**

```python
def test_text_for_prefixes_and_orders():
    own = {"direction": "in", "text": "yes"}
    before = [{"direction": "out", "text": "Are you free Friday?"}, {"direction": "in", "text": "let me check"}]
    assert message_embedding.text_for(own, before) == "me: Are you free Friday?\nthem: let me check\nthem: yes"


def test_text_for_cuts_long_lines():
    out = message_embedding.text_for({"direction": "in", "text": "a" * 5000},
                                     [{"direction": "out", "text": "b" * 5000}])
    assert out == "me: " + "b" * 500 + "\nthem: " + "a" * 1500


def test_embed_stores_one_row_per_text_message_and_is_repeatable(db):
    # conversation with a text, a reaction and an empty text; FakeModel.encode returns unit_vec(i) per input
    assert message_embedding.embed(db, ids + ["0b0e7a52-5d0e-4c1b-9d2a-6f1f0c1d2e3f"], FakeModel()) == 1
    assert message_embedding.embed(db, ids, FakeModel()) == 1      # upsert, still one row
    assert db.execute("SELECT count(*) AS n FROM conversation_message_embeddings").fetchone()["n"] == 1


def test_embed_context_ignores_messages_that_came_later(db):
    # messages at 18:00 (subject) and 18:01; FakeModel records its inputs
    assert fake.inputs == ["them: first"]


def test_process_routes_embed_jobs(monkeypatch):
    # cloud event with attributes {"job": "embed"} and data {"message_ids": ["a"]}
    # -> handlers.embed.run called with that payload; handlers.pipeline.run not called


def test_process_without_job_attribute_is_unchanged(monkeypatch):
    # no attributes -> pipeline; {"folder": "sentitems"} -> sent
```

- [ ] **Step 2: Run**: fails. **Step 3: Implement** the three modules and the `main.py` branch. **Step 4: Run** these and `tests/test_main_folder.py`: pass.
- [ ] **Step 5: Commit** `git commit -m "Embed stored messages with their conversation context"`

---

### Task 11: Read routes — messages and conversations

**Files:**
- Create: `api/routers/messages.py`, `api/routers/conversations.py`
- Modify: `api/main.py`
- Test: `tests/test_messages_router.py`, `tests/test_conversations_router.py`

**Interfaces:**
- Consumes: Tasks 4 to 7; `api/deps.py::get_db`.
- Produces (all `require_reader`):

| Route | `operation_id` | Query | Response model |
|---|---|---|---|
| `GET /messages` | `listMessages` | `handle` (repeatable, at least one), `channel` (repeatable), `direction`, `after`, `before` (a time or a cursor), `include_groups` (false), `limit` (50, 1 to 200) | `MessageList(messages: list[MessageOut], next_before: str \| None)` |
| `GET /messages/{id}` | `getMessage` | `context` (0, 0 to 20) | `MessageDetail(message: MessageOut, conversation: ConversationOut \| None, before: list[MessageOut], after: list[MessageOut])` |
| `GET /conversations` | `listConversations` | `channel` (repeatable), `handle`, `since`, `before`, `limit` (50, 1 to 200) | `ConversationList(conversations: list[ConversationOut], next_before: str \| None)` |
| `GET /conversations/{id}` | `getConversation` | | `ConversationOut` |
| `GET /conversations/{id}/messages` | `listConversationMessages` | `before`, `limit` (50, 1 to 200) | `MessageList` |

- `next_before` is `cursors.make` of the last row when the page is full, else null.
- 422: no `handle`; a handle `handles.normalize` refuses; a naive or unreadable time; `channel=email` or an `e_`/`ec_` id (`email is not served by this route yet`, Plan 2 replaces this).
- 404: an id that is not an id at all, or names nothing.

- [ ] **Step 1: Write the failing tests**, seeded through `tests/factories.py`:
  - `test_list_requires_a_handle` (422).
  - `test_list_finds_the_person_however_the_handle_is_spelled`: seeded as `tel:+15555550101`; `?handle=%2B1%20(555)%20555-0101` and `?handle=5555550101` both return the same two messages, newest first, each with `channel: "imessage"` and an `imessage` block.
  - `test_list_across_channels_and_channel_filter`: iMessage and WhatsApp conversations with the same handle merge by time; `&channel=whatsapp` narrows.
  - `test_list_excludes_groups_unless_asked`.
  - `test_list_pages_with_next_before`: 5 messages, `limit=2` → follow `next_before` to the end, every message once, last page `next_before` null.
  - `test_get_message_with_context`: `?context=1` → `before` and `after` of one each, and the conversation with `message_count`.
  - `test_get_message_404_and_email_422`.
  - `test_conversations_list_filter_by_handle_and_since`, `test_conversation_messages`, `test_conversation_404`.
  - `test_reader_list_enforced` (with `K_SERVICE` set and the caller not on `MESSAGES_READERS`, each of the five routes is 403).
- [ ] **Step 2: Run**: 404s from missing routes. **Step 3: Write both routers.** **Step 4: Run**: pass.
- [ ] **Step 5: Commit** `git commit -m "Read routes: messages by handle, one message, conversations"`

---

### Task 12: Search

**Files:**
- Create: `repo/conversation_search.py`, `repo/email_search.py`, `services/message_search.py`, `api/model.py`
- Modify: `api/routers/messages.py` (`POST /messages/search`), `Dockerfile`
- Test: `tests/test_message_search.py`, `tests/test_search_router.py`

**Interfaces:**
- Produces, `repo/conversation_search.py`: `semantic(conn, vec: list[float], *, channels: list[str] | None, handles: list[str] | None, after, before, limit: int) -> list[dict]` (message rows plus `score` = 1 − cosine distance, best first); `keyword(conn, query: str, *, channels, handles, after, before, limit) -> list[dict]` (`tsv @@ websearch_to_tsquery('simple', query)`, newest first). `handles` matches a message whose conversation's `participants` overlap them.
- Produces, `repo/email_search.py` (reads the classifier's tables, writes nothing): `semantic(conn, vec, *, senders: list[str] | None, after, before, limit) -> list[dict]` and `keyword(conn, query, *, senders, after, before, limit) -> list[dict]`; each row is `messages.*` plus the latest classification's `category` and `importance`, and `score` for `semantic`. `senders` are bare lowercased addresses compared with `lower(sender)`.
- Produces, `api/model.py`: `QUERY_PREFIX = "Represent this sentence for searching relevant passages: "`; `encode_query(text: str) -> list[float]`, loading the model on first use and keeping it for the process.
- Produces, `services/message_search.py`: `SearchRequest(query: str, mode: Literal["semantic", "keyword", "hybrid"] = "semantic", channels: list[Channel] | None = None, handles: list[str] | None = None, after: AwareDatetime | None = None, before: AwareDatetime | None = None, limit: int = 20)` (limit 1 to 50; a blank query is a validation error); `Hit(message: MessageOut, conversation: ConversationOut | None, matched: Literal["meaning", "keyword", "both"], score: float | None, before: list[MessageOut], after: list[MessageOut])`; `SearchResponse(results: list[Hit])`; `search(conn, req: SearchRequest, *, encode: Callable[[str], list[float]]) -> SearchResponse`.
- Produces: `POST /messages/search`, `operation_id` `searchMessages`, `require_reader`, response `SearchResponse`.

**Rules `search` follows:**
- `channels` unset means all four. Stored channels go to `conversation_search`, `email` to `email_search`.
- With `handles`: the stored query gets all of them normalised; the email query gets the addresses of the `mailto:` ones, and when handles are given but none is `mailto:`, email is not searched.
- `semantic`: both lists merged by `score`, best first. `keyword`: merged by time, newest first, `score` null. `hybrid`: reciprocal rank fusion of the semantic list and the keyword list (`1 / (60 + rank)` summed per message), `matched` `both` when a message is in each, `score` the semantic score when it has one.
- Each stored hit carries two messages either side (`around(id, 2)`) and its conversation; an email hit carries neither.
- The semantic stored query sets `SET LOCAL hnsw.ef_search` to `max(100, 4 * limit)` so a filter does not starve the result.

- [ ] **Step 1: Write the failing service tests** (embeddings inserted by hand with `unit_vec`; `encode=lambda q: unit_vec(0)`)

```python
def test_semantic_ranks_by_meaning_across_stored_and_email(db):
    # iMessage message A with unit_vec(0); WhatsApp message B with unit_vec(1);
    # a classifier `messages` row E with message_embeddings unit_vec(0) and a classification 'respond'
    res = search(db, SearchRequest(query="lease"), encode=lambda q: unit_vec(0))
    top_two = {r.message.channel for r in res.results[:2]}
    assert top_two == {"imessage", "email"} and res.results[0].matched == "meaning"
    email = next(r for r in res.results if r.message.channel == "email")
    assert email.message.email.category == "respond" and email.conversation is None
    stored = next(r for r in res.results if r.message.channel == "imessage")
    assert stored.conversation is not None and stored.score == pytest.approx(1.0)


def test_keyword_finds_the_word_and_has_no_score(db):
    # texts "the lease renewal is due" and "see you then"
    res = search(db, SearchRequest(query="lease", mode="keyword"), encode=boom)   # encode must not be called
    assert [r.message.text for r in res.results] == ["the lease renewal is due"]
    assert res.results[0].matched == "keyword" and res.results[0].score is None


def test_hybrid_marks_a_message_found_both_ways(db): ...   # matched == "both", listed once
def test_channel_filter_excludes_email(db): ...            # channels=["whatsapp"]
def test_tel_handle_filters_stored_and_skips_email(db): ...
def test_mailto_handle_filters_email_by_sender(db): ...
def test_context_is_two_either_side(db): ...
def test_a_conversation_of_reactions_and_empty_texts_does_not_break_search(db): ...  # results == []
def test_search_writes_nothing_to_the_classifier_tables(db): ...  # row counts and updated_at unchanged
```

- [ ] **Step 2: Run**: fails. **Step 3: Write the two repo modules, the service and `api/model.py`.** **Step 4: Run**: passes on both drivers.
- [ ] **Step 5: Write the failing router tests**: `api.model.encode_query` monkeypatched; 200 with the union shape; blank query 422; `limit=51` 422; reader list enforced.
- [ ] **Step 6: Add the route. Bake the model into the image**: in `Dockerfile`, after the `pip install` lines, `RUN python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('BAAI/bge-small-en-v1.5')"` and `ENV HF_HUB_OFFLINE=1`, so the API never downloads at request time and needs no Hugging Face token.
- [ ] **Step 7: Verify the image**: `docker build -t inbox-api-test . && docker run --rm --network none inbox-api-test python -c "from api.model import encode_query; print(len(encode_query('lease')))"`. Expected: `384`.
- [ ] **Step 8: Commit** `git commit -m "Search by meaning, keyword or both across stored messages and classified mail"`

---

### Task 13: Handles routes

**Files:**
- Create: `api/routers/handles.py`
- Modify: `api/main.py`
- Test: `tests/test_handles_router.py`

**Interfaces:**
- Consumes: `repo/conversation_messages.py::handle_counts`, `services/handles.py::normalize`.
- Produces (`require_reader`): `GET /handles` (`listHandles`; `channel` repeatable, `limit` 100 (1 to 500), `offset` 0) → `HandleList(handles: list[HandleCount])`; `GET /handles/{handle:path}` (`getHandle`) → `HandleList` with one entry per channel the handle has messages on, an empty list when it has none. `HandleCount(handle: str, channel: StoredChannel, messages_in: int, messages_out: int, first_message_at: AwareDatetime, last_message_at: AwareDatetime)`.

- [ ] **Step 1: Write the failing tests**: counts for Dana on two channels (2 in, 1 out on iMessage; 1 in on WhatsApp); `GET /handles/+15555550101` (URL-encoded) and `GET /handles/tel:+15555550101` return the same two entries; an unknown handle returns `{"handles": []}`; `GET /handles/%20` is 422; `?channel=whatsapp` narrows; reader list enforced.
- [ ] **Step 2: Run**: fails. **Step 3: Implement.** **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `git commit -m "Per-handle message counts"`

---

### Task 14: Heartbeat and sender state

**Files:**
- Create: `repo/agent_state.py`, `services/senders.py`, `api/routers/senders.py`
- Modify: `api/routers/agent.py` (`POST /agent/heartbeat`), `models/conversation.py` (two vocabularies), `clients/otel.py` (`agent_heartbeats` counter `inbox.agent.heartbeats`, labels `channel`, `state`), `api/main.py`
- Test: `tests/test_senders.py`

**Interfaces:**
- Produces, `models/conversation.py`: `AgentState = Literal["ok", "paused", "down"]`; `SenderStateName = Literal["ok", "paused", "down", "silent"]`; `SenderReason = Literal["sending off", "ceiling", "no Full Disk Access", "no Automation permission", "Messages not responding", "bridge down", "auth_required", "browser_unavailable", "rate_limited", "browser_busy", "account paused", "no heartbeat", "graph sign-in failing"]`.
- Produces, `repo/agent_state.py`: `upsert(conn, *, channel, state, reason, sending, last_pass_at, detail) -> None`; `all_(conn) -> list[dict]`.
- Produces, `services/senders.py`: `SILENT_AFTER = timedelta(minutes=10)`; `SenderOut(channel: Channel, state: SenderStateName, reason: SenderReason | None, sending: bool, waiting: int, last_read_at: AwareDatetime | None)`; `senders(conn, now: datetime, *, email_ok: Callable[[], bool]) -> list[SenderOut]`, always four entries in the order imessage, whatsapp, linkedin, email. A stored channel with no row, or whose `updated_at` is older than `SILENT_AFTER`, is `silent` with reason `no heartbeat`. Email is `ok` when `email_ok()` is true, else `down` with `graph sign-in failing`. `waiting` is 0 until Plan 2.
- Produces: `POST /agent/heartbeat` (`require_agent`, not in the schema), body `{channels: [{channel: StoredChannel, state: AgentState, reason: SenderReason | None, sending: bool, last_pass_at: AwareDatetime | None, detail: dict}]}` → 204; `detail` larger than 2,048 bytes of JSON is a 422. `GET /senders` (`listSenders`, `require_reader`) → `SenderList(senders: list[SenderOut])`; `email_ok` is `GraphEmailClient().authenticate_headless()`, any exception counting as false.

- [ ] **Step 1: Write the failing tests**

```python
def test_no_heartbeat_is_silent(db):
    out = senders(db, NOW, email_ok=lambda: True)
    assert [(s.channel, s.state, s.reason) for s in out] == [
        ("imessage", "silent", "no heartbeat"), ("whatsapp", "silent", "no heartbeat"),
        ("linkedin", "silent", "no heartbeat"), ("email", "ok", None)]


def test_fresh_heartbeat_is_reported_and_goes_silent_after_ten_minutes(db):
    # upsert imessage ok, sending True, last_pass_at NOW
    # at NOW + 9 min: ("imessage", "ok", None), sending True, last_read_at == NOW
    # at NOW + 11 min: ("imessage", "silent", "no heartbeat")


def test_paused_with_reason_is_passed_through(db): ...        # "paused", "ceiling"
def test_email_down_when_sign_in_fails(db): ...               # ("email", "down", "graph sign-in failing")
def test_heartbeat_route_upserts_and_refuses_an_unknown_reason(client): ...   # 204, then 422 for reason "disk full: /Users/x"
def test_heartbeat_needs_the_agent_and_senders_needs_a_reader(client, monkeypatch): ...
```

- [ ] **Step 2: Run**: fails. **Step 3: Implement.** **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `git commit -m "Agent heartbeat and per-channel sender state"`

---

### Task 15: The published schema

**Files:**
- Create: `scripts/export_openapi.py`, `openapi.json`, `tests/test_openapi_messages.py`
- Modify: `.github/workflows/ci.yml` (add `api/` to the mypy step only if it passes clean; otherwise leave it)

**Interfaces:**
- Produces: `scripts/export_openapi.py` writing `api.main.app.openapi()` to `openapi.json` (sorted keys, two-space indent, trailing newline); `--check` exits 1 when the file differs.

- [ ] **Step 1: Write the failing tests**

```python
NEW = {("get", "/messages"): "listMessages", ("get", "/messages/{id}"): "getMessage",
       ("post", "/messages/search"): "searchMessages", ("get", "/conversations"): "listConversations",
       ("get", "/conversations/{id}"): "getConversation",
       ("get", "/conversations/{id}/messages"): "listConversationMessages",
       ("get", "/handles"): "listHandles", ("get", "/handles/{handle}"): "getHandle",
       ("get", "/senders"): "listSenders"}


def test_new_routes_have_their_operation_ids():
    paths = app.openapi()["paths"]
    for (method, path), op in NEW.items():
        assert paths[path][method]["operationId"] == op


def test_agent_routes_are_not_published():
    assert not [p for p in app.openapi()["paths"] if p.startswith("/agent")]


def test_message_is_a_union_discriminated_by_channel():
    schema = app.openapi()["components"]["schemas"]["MessageList"]["properties"]["messages"]["items"]
    assert schema["discriminator"]["propertyName"] == "channel"
    assert len(schema["oneOf"]) == 4


def test_existing_email_routes_are_unchanged():
    paths = app.openapi()["paths"]
    assert "/search" in paths and "/emails/send" in paths and "/emails/{message_id}" in paths


def test_committed_schema_is_current():
    assert json.loads(Path("openapi.json").read_text()) == app.openapi()
```

- [ ] **Step 2: Run**: the last test fails (no file). **Step 3: Write the script, run it, commit the file.** Fix any route whose path parameter name or `operation_id` the first test catches. **Step 4: Run**: passes.
- [ ] **Step 5: Commit** `git commit -m "Publish inbox-api's schema; operation ids for the message routes"`

---

### Task 16: Terraform

Use the `/terraform-plan` skill to review; do not apply in this task. Merging to `main` applies Terraform automatically (`.github/workflows/deploy.yml`), so the plan output here is the review.

**Files:**
- Modify: `terraform/pubsub.tf`, `terraform/api.tf`, `terraform/search.tf`, `terraform/variables.tf`, `terraform/terraform.tfvars.example`
- Create: `terraform/agent.tf`

**What changes, exactly:**
- `pubsub.tf`: topic `message-events`, with a comment that it carries message text, so each subscription and dead-letter topic on it is added one by one.
- `search.tf`: `roles/pubsub.publisher` for `google_service_account.search_cf` on `message-events` and on `inbox-messages` (embed jobs), and accessor on the two Grafana secrets read through the existing data sources.
- `agent.tf`: service account `inbox-agent` ("Inbox Mac agent"), `roles/run.invoker` on `inbox-api`, nothing else. No key in Terraform; Plan 3's runbook creates the key file.
- `variables.tf`: `messages_readers` and `messages_senders`, `list(string)`, default `[]`, described as "identities beyond `api_invoker_users` that may read / send messages through inbox-api".
- `api.tf`, on `inbox-api`: memory `2Gi`; env `MESSAGES_READERS = join(",", concat(var.api_invoker_users, var.messages_readers))`, `MESSAGES_SENDERS` likewise with `var.messages_senders`, `MESSAGES_AGENTS = google_service_account.inbox_agent.email`, and `GRAFANA_OTLP_ENDPOINT` / `GRAFANA_OTLP_TOKEN` from the secrets as the processor function has them.

- [ ] **Step 1: Make the edits.**
- [ ] **Step 2: Validate**: `cd terraform && terraform fmt -check && terraform init -backend=false && terraform validate`. Expected: `Success! The configuration is valid.`
- [ ] **Step 3: Plan** with `/terraform-plan`. Expected: adds the topic, the service account and four IAM members; changes `inbox-api` in place (memory, five env vars); destroys nothing.
- [ ] **Step 4: Commit** `git commit -m "Terraform: message-events topic, agent account, caller lists, API memory"`

---

### Task 17: Docs, rollout and the pull request

**Files:**
- Modify: `CLAUDE.md`, `README.md`, `docs/inbox-architecture.md`
- Create: `docs/runbooks/messages.md`

- [ ] **Step 1: Update `CLAUDE.md`**: the "inbox owns mail only" statements in "People ownership" and "Calendar ownership" gain "and, since unified messages, iMessage, WhatsApp and LinkedIn messages (spec `docs/superpowers/specs/2026-12-15-unified-messages-design.md`)"; a new "Unified messages" paragraph under "Project state" saying what Plan 1 shipped and what Plans 2 to 5 will; the Stack table's API row, a `message-events` row, the Code layout (new routers, `api/access.py`, `api/deps.py`, `handlers/embed.py`), the Database section (four new tables, the classifier's untouched, tests need `TEST_DATABASE_URL`), and a Known issues line that every repo statement runs on pg8000 in production and psycopg locally, with the casting rule from Global Constraints. `README.md` and `docs/inbox-architecture.md` get the same facts in brief.
- [ ] **Step 2: Write `docs/runbooks/messages.md`**: the three caller lists and how to add an identity; the deploy order below; how to read `GET /senders`; that a subscription on `message-events` holds message text.
- [ ] **Step 3: Run every check** (the Global Constraints line) with `TEST_DATABASE_URL` set. Expected: all pass, no skips among the database tests.
- [ ] **Step 4: Commit** `git commit -m "Docs: inbox stores and serves messages; runbook"`
- [ ] **Step 5: Open the pull request** with `/pr-open`. Its description lists the deploy order.
- [ ] **Step 6: Deploy, in this order, each step confirmed with the owner before it runs** (they change production):
  1. The schema first, with the command in `CLAUDE.md` ("After a successful apply ... run the schema migration"). It is additive and repeatable, and the running code ignores the new tables. Verify with the `querying-inbox-db` skill: the four tables exist and `SELECT count(*) FROM messages` is unchanged from before.
  2. Merge. `deploy.yml` runs `terraform apply -auto-approve` on any `terraform/**` change (so the plan reviewed in Task 16 is what gets applied: re-run `/terraform-plan` on the final commit and confirm it still destroys nothing) and rolls `inbox-process`; `deploy-api.yml` rolls `inbox-api`. If the image lands before the apply, the new routes answer 403 until the lists arrive, and nothing calls them yet.
  3. Watch both workflows to green with the `monitoring-inbox-deploy` skill.
- [ ] **Step 7: Verify in production**, as the owner's identity:
  - `GET /senders` → 200, three `silent` channels and `email` `ok`.
  - `GET /messages` → 422; `GET /messages?handle=tel:%2B15555550101` → 200 with an empty list.
  - `POST /messages/search` with `{"query": "invoice"}` → 200 with email results from the classifier's tables (the first call may take several seconds while the model loads; record the time, and if it is over 20 s, raise it for Plan 2 rather than tuning here).
  - `POST /agent/ingest` as the owner → 403.
  - `POST /search` and `GET /emails/{id}` behave as before.
  - Nothing is ingested in production by this plan; the first real batch comes from Plan 3's agent.
