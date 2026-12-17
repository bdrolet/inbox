# Unified messages: carried forward from Plan 1

What Plan 1 (store and read) left open, from its reviews. Each later plan
takes its lines when it is written. Spec:
`docs/superpowers/specs/2026-12-15-unified-messages-design.md`.

## Decisions waiting on the owner

- **A sender that is neither a phone number nor an address.** SMS senders
  such as `AMAZON`, and business ids such as `urn:biz:<uuid>`, have no
  spelling in the spec's three (`tel:`, `mailto:`, `linkedin:`). Today
  `AMAZON` is `bad handle`, which rejects its whole batch with a 422, and
  a `urn:biz:` id comes out as a meaningless `tel:`. The Mac agent saves
  its cursor only after a successful post, so one such message would stall
  the channel. Must be settled before Plan 3. The same decision covers an
  address containing whitespace and a lone surrogate character in a text
  (still a 500).
- **Search and iMessage groups.** `POST /messages/search` includes group
  conversations; `GET /messages` excludes them unless `include_groups`.
  The spec is silent on search.
- **`GET /messages?handle=mailto:...` with no `channel`** returns stored
  messages only, without saying email is not served yet. Plan 2 makes it
  moot by serving email.
- **`inbox-redirect` shares the database user** with `inbox-api`, so the
  public redirector's credentials can read the new tables.
- **Handles in Cloud Run's platform request log.** The app logs route
  templates only and uvicorn's access log is off, but Cloud Run records
  full URLs, so a handle in a query string or path is in that log.

## Plan 2 (sends and email)

- **First task: one process-wide Cloud SQL `Connector`** in
  `clients/db.py` (`refresh_strategy="lazy"`), in its own commit. Today
  every request builds a `Connector` that is never closed (a thread, an
  event loop and an hourly certificate refresh each). It predates this
  work, but the agent posting every 120 seconds would leak about 1,400 a
  day. It changes the live email pipeline's connection path. Must land
  before Plan 3's agent runs.
- A request-validation error handler that never echoes input (a 422 body
  repeats the request today; a NaN inside the echoed value is a 500), and
  a global exception handler so a database error never carries row values
  into a traceback.
- A text cut at 100,000 characters is flagged only in `raw`, which the API
  does not expose: add a field or document it.
- An embed-publish failure holds back that batch's announcements until the
  repeat; publishes are serial.
- `GET /senders` signs in to Graph on every request: cache for a minute.
- Search: context is read per hit (about four queries each); the email
  query selects the unused `messages.raw`.
- `repo/conversations.list_` cannot page past conversations whose
  `last_message_at` is NULL.
- `embed_lag` is inflated by re-embeds and backfills.
- The app's INFO logs, which include the caller's address, now go to
  Grafana as well.

## Plan 3 (Mac agent and helper)

- Task 1 of Plan 1 (how macOS attributes the helper's access) decides the
  design; its findings file is
  `docs/superpowers/specs/2026-12-17-helper-permission-findings.md`.
- The agent's service-account identity token must carry an `email` claim
  (`includeEmail` with `generateIdToken`), or every `/agent/...` call is a
  403.
- Pace backfill embed jobs: they share `inbox-process`'s three instances
  with live email.
- Batches of up to 500 messages do about 500 serial publishes; the API's
  timeout is 300 seconds. Prefer smaller batches from the agent.
- Two concurrent posts of the same batch can deadlock; Postgres aborts one
  and the repeat repairs it. One agent instance (the lock file) avoids it.
- `00` international prefixes are not normalised to `+`.

## Other clients (their own projects)

- `pipelines-api` and the tasks functions may invoke `inbox-api` but are on
  no caller list, so the message routes answer them 403 until
  `messages_readers` / `messages_senders` name them (bare addresses).
- The published schema is `openapi.json`; `scripts/export_openapi.py
  --check` can fail if FastAPI or Pydantic versions drift between CI and a
  local checkout. Pin them if it flaps.
