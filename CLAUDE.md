# Inbox

Unified message triage system. Classifies incoming email into five action-oriented categories using Claude Sonnet, with a retrieval-augmented feedback loop that improves over time.

See `docs/inbox-architecture.md` for the full design and `docs/v1-implementation.md` for the phase-by-phase build plan.

## Project state

**Phases 1–4 complete** — full classification pipeline live: emails received via Graph webhooks, embedded with bge-small, classified by Claude Sonnet with retrieval-augmented context, tagged with Outlook color categories, and urgent messages push to phone via ntfy with action buttons that feed corrections back to the vector store.

**Deferred folder moves (shipped):** classified mail is tagged immediately but stays in the Inbox during the day. The `inbox-sweep` Cloud Function (Cloud Scheduler, 5 AM America/New_York) files each message into the folder implied by its **current** Outlook category tag — so a correction made during the day is honored at move time. The sweep is stateless ("tagged + in Inbox → file by tag"); a `keep_until:<YYYY-MM-DD[THH:MM]>` Outlook category holds a message in the Inbox past the sweep. "Open in Outlook" links are `inbox-redirect` URLs (`/r/{uuid}`) that resolve the live webLink via the message's **immutable** Graph ID, so links survive the move. See `docs/superpowers/specs/2026-07-14-deferred-folder-moves-design.md`.

**Tasks-service extraction (shipped):** inbox owns classification only — it no longer talks to Asana. For every processed email (all five categories) the dispatch handler publishes one `email_classified` event, and the labeling service publishes `label_applied` feedback events (human confirmations/corrections), both to the inbox-owned `email-events` Pub/Sub topic. The separate `tasks` repo (github.com/bdrolet/tasks) subscribes to that topic and owns all Asana task policy, enrichment (summaries, deadlines), and creation. Urgent ntfy pushes still click through to the source email via the `/r/{uuid}` redirector; the Asana task itself now shows up moments later, created by the tasks service. See `docs/superpowers/plans/2026-07-16-email-events-extraction.md`.

**Calendar ownership (schedule v1.1, shipped):** inbox owns mail only and, since unified messages, iMessage, WhatsApp and LinkedIn messages (spec `docs/superpowers/specs/2026-12-15-unified-messages-design.md`) — classification, tagging, and the `email_classified` feed. The separate `schedule` repo (github.com/bdrolet/schedule) owns *everything* calendar: it reads `.ics` attachments via Graph using the event's `graph_message_id`/`has_attachments` (and `is_meeting_message` for Exchange-native meeting requests, which carry no `.ics`), mirrors invites into Google Calendar by iCalendar UID, and writes Ben's RSVPs back to his Exchange calendar via Graph (`/me/events/{id}/accept|decline|tentativelyAccept`) — sharing this repo's Azure app + `msal-token-cache` (schedule's SAs have accessor + versionManager on it). Inbox has no calendar code, no `calendar_invites` table, no `/calendar` webhook route and no `inbox-calendar` topic. Do not add calendar logic here again. See schedule's `docs/superpowers/specs/2026-08-17-invite-mirroring-rsvp-relay-design.md`.

**People ownership (shipped):** inbox owns mail only and, since unified messages, iMessage, WhatsApp and LinkedIn messages (spec `docs/superpowers/specs/2026-12-15-unified-messages-design.md`). The separate `people` repo (github.com/bdrolet/people) owns everyone Ben corresponds with — Google Contacts (source of truth), a derived `people` index, a HubSpot mirror capped at 1000 most-recent contacts, and `people-api`. Inbox publishes `email_classified` (unchanged) and a new `email_sent` event from a second Graph subscription on Sent Items (`clientState` `inbox-webhook-sent`, secret `graph-sent-subscription-id`); the webhook stamps a `folder` Pub/Sub attribute and `main.py::process` routes `sentitems` to `handlers/sent.py`, which publishes and stores nothing. At classify time the pipeline fetches sender context from `people-api` (`clients/people_api.py`, 2 s timeout, fail-open; authenticated with a Google ID token minted for the `inbox-process-cf` SA by `clients/gcp_auth.py` — people-api is behind Cloud Run IAM, no shared secret). The `senders` table and HubSpot client are gone. Do not add contact or HubSpot logic here again. See `docs/superpowers/specs/2026-09-03-people-service-extraction-design.md`.

**Bounce events (shipped):** when an inbound message is a non-delivery report (sender local part `postmaster`/`mailer-daemon`, a `message/delivery-status` attachment, or a subject starting `Undeliverable:`, `Delivery Status Notification (Failure)`, `Mail delivery failed` or `Delivery has failed`; delay/success notices such as `Delivery delayed` or DSN groups whose `Action` is not `failed` are ignored), `handlers/bounce.py::maybe_publish` (called from `handlers/pipeline.py` after the duplicate check, once the message row and embedding are committed) publishes an `email_bounced` event with `event`, `message_id`, `graph_message_id`, `conversation_id`, `received_at`, `failed_recipients`, `status`, `diagnostic`, `original_subject` and `original_graph_message_id`; the NDR is still classified and dispatched as before. Exchange Online NDRs come from a `MicrosoftExchange…@` sender with no DSN part and are parsed from the body (`Your message to … couldn't be delivered`, plus `Status code:` for status/diagnostic). The `people` repo consumes it; `tasks` and `schedule` ignore unknown event names. `POST /emails/{id}/reply` accepts optional `to` and `cc` lists (400 if `reply_all` is combined with `to`), `POST /emails/drafts/{id}/send` returns `{"status": "sent", "id": ...}`, and `POST /search` results carry `is_draft` (Graph mode; null in db mode) so a consumer can tell Drafts from Sent Items.

**Inbox grooming (shipped):** the 5 AM sweep also grooms what it can't file. Urgent messages older than 3 days are re-triaged by Claude using the message content and the text of Ben's latest reply in the thread (if any): `still_urgent` re-holds them via a `keep_until:+3d` tag (re-checked every 3 days), `needs_response` demotes them to `respond`/`reply_required`, `resolved_or_expired` archives them. Verdicts are policy, never human feedback — they don't touch `current_label`. Untagged Inbox mail older than 24 h is republished (≤50/night) to the `inbox-messages` topic for normal classification; the processor repairs missing tags on duplicate notifications, so republishing is a safe universal repair. See `docs/superpowers/specs/2026-07-17-inbox-grooming-design.md`.

**Unified messages, Plan 1: store and read (shipped in code; rollout in `docs/runbooks/messages.md`):** inbox stores iMessage, WhatsApp and LinkedIn messages that a Mac agent posts to `POST /agent/ingest`, announces each new one as a `message_received` or `message_sent` event on the `message-events` topic, embeds it on the existing `inbox-messages` topic (attribute `job=embed`, handled by `handlers/embed.py` in `inbox-process`), and serves it through `GET /messages`, `GET /messages/{id}`, `POST /messages/search`, `GET /conversations[/{id}[/messages]]`, `GET /handles[/{handle}]` and `GET /senders`. Nothing is ingested until Plan 3's agent runs. The five plans: 1 store and read (this); 2 the `sends` queue, `/agent/claim|report|touch`, the sweep, email through the common routes (read, list, keyword search, send), `message_send_finished`; 3 the Mac agent and Swift helper (iMessage, WhatsApp, backfill); 4 LinkedIn; 5 the `inbox messages` command, three skills and two agents. In Plan 1 email through the common routes is partial: `POST /messages/search` also covers received mail the classifier stored, but `GET /messages?channel=email` and `GET /messages/{id}` for an email id answer 422 `email is not served by this route yet` until Plan 2. A WhatsApp group is never stored. Never touch the classifier's tables from the message code. Details: ingest answers 503 `publish failed` when a publish fails (the agent posts the batch again; `conversation_messages.announced_at` and `embed_requested_at` record what was published, so a repeat announces and requests embedding only for what is still owed; `backfill` batches are never announced); handles have one spelling each (`tel:+15555550101`, `mailto:dana@example.com`, `linkedin:dana-okafor`, `whatsapp:<n>`, and `me` for the owner's own sends); the model `BAAI/bge-small-en-v1.5` (384 dimensions) is baked into the `inbox-api` image (`HF_HUB_OFFLINE=1`, 2Gi) to embed the query; `openapi.json` is committed and `scripts/export_openapi.py --check` runs in CI (`/agent/...` routes are not in it).

**Message access:** three lists, each a comma-separated env var of bare emails, read on every call: `MESSAGES_READERS` (the read, search, conversation, handle and sender routes), `MESSAGES_SENDERS` (reserved for Plan 2's send routes) and `MESSAGES_AGENTS` (`/agent/...`, the `inbox-agent` service account only). `api/access.py` fails closed on Cloud Run (an identity on no list gets 403) and checks nothing locally (`K_SERVICE` unset). The caller is read from `X-Serverless-Authorization` when present, else `Authorization` (`api/caller.py::identity_header`; never fall back from the first). The app's own request log (`api/caller.py`) carries the method, the route template, the status and the caller, never a path or query string (a handle may be in it); uvicorn's access log, which prints both, is off (`--no-access-log` in the `Dockerfile`, `tests/test_dockerfile.py`). Cloud Run's platform request log still records full URLs, so treat it as sensitive. Message text, names and handles are never logged or used as metric labels.

**Phase 5 remainder:** the old Cloud Run Job is already decommissioned (`docs/v1-implementation.md`); what's left is seeding the vector store with human-confirmed labels — an interactive `scripts/bootstrap_labels.py` session driven by Ben.

## Development workflow

When implementing new code in this repo, open a pull request rather than committing to `main`:

1. Create a feature branch off `main` before making changes (never commit code changes directly to `main`).
2. Once the change is implemented and verified, open the PR using the `/pr-open` skill — it pulls the base branch, creates the feature branch, commits, pushes, and writes a rich PR description. Don't hand-roll `git push` + `gh pr create` for this repo.
3. Do this proactively when work is complete — don't wait to be asked. (Still hold off if the change is incomplete, exploratory, or the user signalled they're mid-iteration.)

This overrides the default "commit or push only when asked" behavior for code changes in this repo.

## Stack

| | |
|---|---|
| **GCP project** | `bens-project-462804`, `us-central1` |
| **Worker** | Cloud Function `inbox-process` (Pub/Sub event trigger, scale-to-zero) |
| **Sweep** | Cloud Function `inbox-sweep` (HTTP, Cloud Scheduler `0 5 * * *` America/New_York) — files Inbox mail by its current category tag; re-triages stale urgent mail via Claude; republishes untagged mail for classification |
| **API** | Cloud Run service `inbox-api` (FastAPI, 2Gi) — email search + outbound email, stored message reads and search, the agent's ingest and heartbeat; behind Cloud Run IAM plus the `MESSAGES_*` caller lists |
| **Redirector** | Cloud Run service `inbox-redirect` — `GET /r/{uuid}` only, public by design (ntfy taps carry no credential); same image as inbox-api, entrypoint `api.redirect_app:app`; SA `inbox-redirect@` with DB + MSAL + Azure app secrets only (`terraform/redirect.tf`) |
| **Database** | Cloud SQL Postgres 16 + pgvector, `bens-project-462804:us-central1:inbox`, db `app` |
| **Email source** | Microsoft Graph API (Outlook/Office 365), MSAL auth |
| **LLM** | Claude Sonnet via Anthropic API |
| **Trigger** | Graph change notifications (Inbox + Sent Items subscriptions) → webhook CF → Pub/Sub (folder attribute) → processor CF |
| **Domain events** | Pub/Sub topic `email-events` (inbox-owned) — `email_classified` + `label_applied` + `email_sent` + `email_bounced` events; consumed by the separate `tasks` repo (github.com/bdrolet/tasks), which owns Asana, the `schedule` repo (github.com/bdrolet/schedule), which owns Google Calendar, and the `people` repo (github.com/bdrolet/people), which owns contacts |
| **Message events** | Pub/Sub topic `message-events` (inbox-owned) — `message_received` and `message_sent` for each new stored iMessage, WhatsApp or LinkedIn message (text cut at 10,000 characters). The payload holds message text: add subscriptions one by one, never by a wildcard grant. No consumer yet; embed jobs travel on `inbox-messages` with attribute `job=embed` |
| **Notifications** | Self-hosted ntfy at `ntfy.drolet.ai`, topic `inbox` |
| **GCP infra** | `terraform/` (Cloud Functions, Pub/Sub, Cloud SQL, Scheduler, Secrets, IAM) |

## Code layout

```
clients/          External connections (Graph API, DB, Claude, bge model, ntfy)
models/           Shared types — Message TypedDict, Category enum (no logic)
repo/             Database read/write (messages, classifications, embeddings, tags)
services/         Business logic — one concern per file
handlers/         Multi-service orchestration (pipeline, per-category actions)
  sent.py         Handles Sent Items notifications — publishes email_sent, stores nothing
  embed.py        Embed job (`job=embed`): embeds stored messages with their conversation context
functions/        Cloud Function entry points (standalone, minimal deps)
  webhook/        Receives Graph notifications → publishes to Pub/Sub
  renew/          Renews both Graph subscriptions (Inbox, Sent Items) every 2 days
api/              FastAPI app (Cloud Run service inbox-api)
  routers/        search.py (mailbox/group/DB search), emails.py (draft, attach, send), redirect.py (/r/{uuid} → live webLink),
                  messages.py, conversations.py, handles.py, senders.py (reads, behind `require_reader`), agent.py (`/agent/ingest`, `/agent/heartbeat`, hidden from the schema)
  access.py       The three caller lists (`require_reader|sender|agent`)
  caller.py       Caller logging middleware and the identity-header helpers
  deps.py         `get_db`: one connection per request, committed on success
  model.py        The query-embedding model, loaded once per process
main.py           Processor + sweep Cloud Function entry points (Pub/Sub event trigger; sweep is HTTP)
scripts/          Entry points and one-off jobs
  bootstrap_labels.py  Interactive human-labeling session (seeds current_label)
  migrate_db.py   One-shot schema migration
terraform/        GCP resources (Cloud Functions, Pub/Sub, Cloud SQL, Scheduler, Secrets, IAM)
docs/             Architecture and implementation docs
```

## Layer rules

- `clients/` — I/O only, no business logic
- `repo/` — DB read/write only; takes an open `psycopg.Connection`; never opens its own connection
- `services/` — calls `clients/` and `repo/`; owns one concern
- `handlers/` — orchestrates multiple services; entry points for the pipeline and action dispatch
- `models/` — pure types; no imports from other layers

## Database

Cloud SQL Postgres 16 + pgvector. Connection name: `bens-project-462804:us-central1:inbox`, database `app`.

**In production** (Cloud Function): `clients/db.py` uses the Cloud SQL Python Connector via `CLOUD_SQL_CONNECTION_NAME` env var. Credentials (`POSTGRES_USER`, `POSTGRES_PASSWORD`) injected from Secret Manager.

**Locally**: set `POSTGRES_HOST`, `POSTGRES_PORT`, `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB` and leave `CLOUD_SQL_CONNECTION_NAME` unset — `clients/db.py` falls back to direct psycopg connect.

Schema: `repo/schema.sql`. The classifier's four tables, which the message code only reads: `messages`, `message_embeddings`, `classifications`, `tags`. Four more for unified messages: `conversations`, `conversation_messages`, `conversation_message_embeddings`, `agent_state`. Repo tests need `TEST_DATABASE_URL` (a database whose name ends `_test`; without it they skip) and run on both psycopg and pg8000.

Key invariant: **`message_embeddings.current_label` is only set by human feedback** (`human_confirmation` or `human_correction`). LLM-assigned labels never go into this column.

## Graph API auth

`clients/azure/graph_email_client.py` handles auth in two modes:
- **Interactive** (local): device code flow, token cached in `~/.inbox-token-cache.json`
- **Headless** (Cloud Function): MSAL token loaded from Secret Manager secret `msal-token-cache`, refreshed silently, written back

Headless mode is triggered by the presence of `GCP_PROJECT_ID` env var. The processor CF SA `inbox-process-cf@bens-project-462804.iam.gserviceaccount.com` has Secret Manager accessor + version manager roles on `msal-token-cache`.

## Graph subscription

There are two Graph change-notification subscriptions, both pointed at the webhook Cloud Function URL: one on the Inbox (`clientState` `inbox-webhook`) and one on Sent Items (`clientState` `inbox-webhook-sent`, resource `me/mailFolders/sentitems/messages`) that feeds the `email_sent` event. Both expire every ~3 days and are renewed automatically by the `inbox-renew` Cloud Function via Cloud Scheduler. Both are registered with `Prefer: IdType="ImmutableId"`, so `resourceData.id` in notifications is an **immutable** Graph ID (stable across folder moves).

Webhook CF URL: `https://inbox-webhook-aizbgjlava-uc.a.run.app`

Active subscription ID: `a250d513-059e-4624-9121-7dca3954c4c9`. **The authoritative values are the `graph-subscription-id` (Inbox) and `graph-sent-subscription-id` (Sent Items) Secret Manager secrets**, which the `inbox-renew` CF reads, renews every 2 days, and rewrites on self-heal — Terraform seeds them once but never overwrites them (`lifecycle.ignore_changes` in `terraform/secrets.tf`). The `terraform.tfvars` / GitHub Actions `GRAPH_SUBSCRIPTION_ID` values only matter for the initial seed of a fresh secret; keep them roughly in sync for disaster recovery.

To re-register (e.g. after a subscription expires — `register()` sends the immutable-ID header):
```python
from clients.azure import GraphEmailClient
from clients.graph_subscriptions import register

c = GraphEmailClient()
c.authenticate_headless()  # or authenticate_interactive() locally
result = register(c, "https://inbox-webhook-aizbgjlava-uc.a.run.app")
print(
    result["id"]
)  # write to the graph-subscription-id secret (authoritative); update GRAPH_SUBSCRIPTION_ID for DR

sent_result = register(
    c,
    "https://inbox-webhook-aizbgjlava-uc.a.run.app",
    resource="me/mailFolders/sentitems/messages",
    client_state="inbox-webhook-sent",
)
print(sent_result["id"])  # write to the graph-sent-subscription-id secret
```

## Local development

```bash
python3.13 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env  # fill in CLIENT_ID, CLIENT_SECRET, TENANT_ID, ANTHROPIC_API_KEY, ...
.venv/bin/python .claude/skills/testing-inbox-pipeline/scripts/run-pipeline-local.py  # full pipeline against a real email, no GCP_PROJECT_ID set
```


## Terraform

Use the `/terraform-plan` and `/terraform-apply` skills when making changes to Terraform files. These handle credential checks, run the command, and post results as a PR comment automatically.

First-time setup only — copy and fill in `terraform.tfvars`:
```bash
cd terraform && cp terraform.tfvars.example terraform.tfvars  # fill in secrets + db_password
terraform init
```

All GCP resources are in `terraform/` and fully applied. `terraform.tfvars` is gitignored; contains secrets and `db_password`.

After a successful apply that creates Cloud SQL, run the schema migration:
```bash
CLOUD_SQL_CONNECTION_NAME=bens-project-462804:us-central1:inbox \
  POSTGRES_USER=inbox POSTGRES_PASSWORD=<db_password> POSTGRES_DB=app \
  python scripts/migrate_db.py
```

## Secrets

| Secret Manager key | Used by |
|---|---|
| `client-id`, `client-secret`, `tenant-id` | Graph API auth (processor/webhook/renew CFs + `inbox-api`) |
| `anthropic-api-key` | Processor CF |
| `msal-token-cache` | Processor CF + renew CF + `inbox-api` — MSAL refresh token. **Versions are runtime-owned, not Terraform-seeded**: every writer adds a version on refresh, then **destroys** all but the newest `MSAL_CACHE_KEEP_VERSIONS` (default 3) enabled versions |
| `inbox-db-password` | Processor CF + `inbox-api` — Cloud SQL password |
| `ntfy-token` | Processor CF — ntfy server access token |
| `webhook-label-token` | Processor CF + webhook CF — authenticates `/label` action button callbacks. **Owned by the platform state (`~/src/infra`)**; read here via data source |
| `grafana-otlp-endpoint`, `grafana-otlp-token` | Processor + webhook CFs — OTel metrics/traces export to Grafana Cloud. **Owned by the platform state (`~/src/infra`)**; read here via data source |
| `asana-api-key` | **Owned by the platform state (`~/src/infra`)** for the tasks repo (github.com/bdrolet/tasks) — inbox no longer references it |
| `hf-token` | Processor CF — Hugging Face auth for bge model download |
| `graph-subscription-id` | Renew CF — Inbox subscription to renew/self-heal |
| `graph-sent-subscription-id` | Renew CF — Sent Items subscription to renew/self-heal |

## Migration phases

| Phase | Status | What it adds |
|-------|--------|-------------|
| 1 | **Complete** | DB schema, processor CF, webhook CF, Cloud SQL, Pub/Sub, Graph subscription |
| 2 | **Complete** | bge-small embeddings + pgvector retrieval |
| 3 | **Complete** | Claude Sonnet, 5-category + P0–P3 importance, retrieval-augmented prompt |
| 4 | **Complete** | ntfy push notifications, Outlook color-category tagging, human feedback loop |
| — | **Complete** | Deferred folder moves: `inbox-sweep` CF (5 AM ET) files by tag, `keep_until` holds, immutable IDs + `/r/{uuid}` redirector |
| — | **Complete** | Tasks-service extraction: `email_classified`/`label_applied` events on the `email-events` topic; Asana task creation + enrichment moved to the tasks repo |
| 5 | **Partial** | Cloud Run Job decommissioned (see `docs/v1-implementation.md` Phase 5); remaining: bootstrap labels via `scripts/bootstrap_labels.py` (interactive) |

## Known issues / gotchas

- **Cloud SQL Python Connector**: connector v1.20.3 does not support the `"psycopg"` driver at all (only pg8000/asyncpg/pymysql/pytds). `clients/db.py` uses pg8000 with a `_Pg8000Conn` wrapper that implements psycopg3's `conn.execute()` API and dict-row behaviour. The direct (local) path still uses psycopg3 natively.
- **`clients/db.py` local fallback**: set `POSTGRES_HOST` (not `CLOUD_SQL_CONNECTION_NAME`) for a direct psycopg3 connection to a local Postgres instance.
- **Both drivers**: every repo statement runs on pg8000 in production and psycopg locally, and the database tests run each on both. So: `%s` placeholders only; a `::text[]` (or `::uuid[]`) cast on every array parameter; a `::jsonb` cast on every `Jsonb(...)` parameter; a `::vector` cast on every vector parameter (passed as text from `repo/vectors.py::to_text`); no `executemany`.
