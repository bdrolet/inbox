# Unified messages: one message model for email, iMessage, WhatsApp and LinkedIn

Date: 2026-12-15. Status: draft for the owner's approval.

## Intent

Inbox already owns email: it reads it, stores it and sends it. iMessage and
WhatsApp are handled elsewhere, twice: the `people` repo imports snapshots of
both into its own tables and runs the local servers that read and send them,
and the `pipelines` repo runs a Mac worker that reads the conversations of
people in its funnels and sends its approved drafts. A third repo,
`job-search`, is about to start sending messages.

LinkedIn messages are split the same way: people holds a snapshot from
LinkedIn's data export and runs the paced send queue, and the pipelines
worker reads threads through a signed-in headless browser.

The owner wants one place for messages. Inbox reads every iMessage, WhatsApp
and LinkedIn message, stores it, and serves one API to send, read and search
across channels. Every other service uses that API and stops keeping its own
copy.

The owner wants a message to be one domain object with types: email, a text
(iMessage or SMS), WhatsApp, LinkedIn. What every message has in common is
handled the same way for every type; what only one type has (an email's
subject, recipients, category and drafts) hangs off that type. Email is
brought up to the same footing as the new channels, not left as the old
special case beside them.

This document covers the inbox side only. It is the first of four projects:

1. **Inbox** (this document): storage, the API and the Mac service.
2. **Job-search**: sends through inbox, as the first client.
3. **People**: drops its `imessage_*`, `whatsapp_*` and `linkedin_messages`
   tables, import scripts, local iMessage server and LinkedIn send queue
   (`linkedin_outbox`, `scripts/linkedin_sender.py`); its message skills use
   inbox.
4. **Pipelines**: keeps drafts and approvals, calls inbox for messages and
   sends, and reacts to inbox's events. Its Mac worker keeps only the reading
   of LinkedIn profiles for research.

Projects 2 to 4 get their own designs. This one has to leave them able to
work; "What the clients need" below lists what that means.

## Goals

- Every iMessage and WhatsApp message on the owner's Mac, in both directions
  and including group chats, is stored in inbox within about two minutes of
  arriving.
- Email is at parity: sent mail is stored as well as received, email has
  conversations, and it is read, searched, sent and announced through the
  same routes and events as the other types. What email has beyond the common
  model keeps working as it does today.
- Every LinkedIn conversation with news is read and stored, at the pace
  LinkedIn tolerates (see "LinkedIn"), which is slower than two minutes.
- One API to read conversations and messages, to search them by meaning, and
  to send a message on a named channel (`imessage`, `whatsapp`, `linkedin`,
  `email`).
- An event is published when a message arrives or is sent, so a client can
  react without polling.
- A Mac service owned by inbox does the reading and the sending. It runs under
  launchd all the time. Full Disk Access and the Messages permission are held
  by a small native helper, never by a shared interpreter.
- A send is never repeated when its outcome is unknown.

## Non-goals

- Reading LinkedIn profiles. That is research, not a message; it stays in
  the pipelines worker and shares the one signed-in browser.
- LinkedIn connections and recommendations, which people also imports.
- Triage of anything but email: no classification, tags, ntfy pushes or task
  creation for texts, WhatsApp or LinkedIn. Classification stays an email
  feature, exactly as it is.
- Shared mailboxes and Microsoft 365 groups. Only the primary mailbox is
  stored, as now; the others stay reachable through the existing live
  `/search`.
- Changes in job-search, people or pipelines. Their tables and workers keep
  running until their own projects move them.
- Uploading attachments. A message records that it has attachments and their
  types; the files stay on the Mac.
- Deciding whether a message should be sent. Approval is the caller's job.
- Resolving people. Inbox knows handles (a phone number, an email address, a
  WhatsApp id), never who they belong to; `people-api` owns that.

## Anti-goals

- A message sent twice, or sent after the caller cancelled it.
- Message text or names in logs, metric labels or event payloads. Phone
  numbers and addresses never appear in logs or metric labels; an event may
  carry a handle (see "Events").
- Text messages changing how email is classified.
- A Mac service that needs Full Disk Access on a shared interpreter (the
  Homebrew `node` or `python`). That was the reason the pipelines worker never
  ran iMessage under launchd.

## Constraints

- Inbox's layering holds: `clients/` I/O only, `repo/` all SQL, `services/`
  one concern each, `models/` pure types.
- `inbox-api` is behind Cloud Run IAM. Callers present Google identity tokens.
  Today the API never rejects a caller itself (`api/caller.py` only logs).
- The database is Cloud SQL Postgres 16 with pgvector, database `app`. The
  embedding model is `BAAI/bge-small-en-v1.5` (384 dimensions), loaded today
  only in the `inbox-process` Cloud Function.
- `message_embeddings.current_label` is set only by human feedback. The
  classifier's neighbour query reads only rows where it is set
  (`repo/embeddings.py::retrieve_neighbors`), so embeddings of text messages,
  which never get a label, cannot reach the classifier.
- The Mac must be awake for anything to be read or sent.
- WhatsApp goes through the existing third-party bridge (a linked device kept
  up by launchd agent `cloud.drolet.people.whatsapp-bridge`, store in
  `~/.whatsapp-mcp/src/whatsapp-bridge/store/`, send API on
  `127.0.0.1:18765`). This project uses it as it is; the people project
  decides where its install script lives.
- No personal data in the repo. Tests use invented people and handles.

## Approaches considered

For the Mac service, which is where Full Disk Access is solved:

1. **Move the pipelines worker into inbox as it is.** Fastest, and the code is
   proven. It does not solve Full Disk Access (it runs on the shared Homebrew
   `node`), it still launches the people repo's iMessage server, and it puts a
   TypeScript package in a Python repo.
2. **A Python command-line service in inbox, shipped as its own signed
   binary.** People's `chat.db` reader and Messages sender are already Python
   and move into inbox. Packaged as a standalone executable run by launchd, so
   Full Disk Access goes to that binary alone. The cost is rewriting the
   worker's send bookkeeping in Python.
3. **A tiny signed helper that only reads `chat.db`, plus a worker for the
   rest.** Smallest footprint for the permission, but two programs to build,
   install and keep in step.

**The owner first picked 2, then 3.** The owner has no Apple Developer ID
certificate. With an ad-hoc signature macOS ties a permission to the exact
build, so a packaged Python service would be expected to lose Full Disk
Access and the Messages permission on every rebuild. A small native helper
that rarely changes keeps its grants, and the Python service around it runs
unpackaged and can be updated freely. The service is still Python, in inbox,
from people's code, as in 2; only the two operations that need a permission
live in the helper.

For how pipelines relates to inbox's storage, the owner picked: pipelines
keeps drafts and approvals, asks inbox for messages, and subscribes to an
inbox event for arrivals. That fixes what inbox's events must carry.

## Decisions the owner made

- Inbox stores all messages, not only those of people some client watches.
- LinkedIn is a channel from the start, alongside iMessage and WhatsApp.
- A message is one domain object with types, and email is brought to parity
  with the other types. Email may keep features the others lack, and a common
  feature that makes no sense for a type may be absent there.
- The message skills move to inbox.
- A background program on the Mac does the reading, on a 120-second pass,
  kept running by launchd.
- Search is semantic.
- Other services read, send and search through inbox, and their own storage
  is removed (in their own projects).
- The Mac service is a Python service with a small native helper that holds
  the permissions (approach 3).
- The send ceiling is 50 per channel in any rolling hour.

Everything below this line that is not one of those is the designer's call
and is marked "(call)" where it is a real choice.

## Design

### The message model

One `Message`, with a `channel` that is its type: `email`, `imessage`,
`whatsapp`, `linkedin`. `imessage` means whatever the Messages app carries,
SMS and RCS included; which one is recorded on the message (call: the name
pipelines and people already use for the channel is kept).

Every message has, whatever its type:

| Field | Meaning |
|---|---|
| `id` | Inbox's own id. |
| `channel` | The type. |
| `conversation_id` | The thread it belongs to. |
| `direction` | `in` or `out`. |
| `sender` | A handle. The owner's own for `out`. |
| `text` | The plain text. For email, the body as text. |
| `occurred_at` | When it was sent or received. |
| `external_id` | The channel's own id. |
| `kind` | `text`, `reaction`, `system`. |
| `has_attachments` | Whether it carried files. |
| `send_id` | The send it came from, when inbox sent it. |

And one block of its type's own fields:

| Type | Its own fields |
|---|---|
| `email` | `subject`, `to`, `cc`, `mailbox`, `category`, `importance`, `is_meeting_message`, `web_link`, the Graph ids |
| `imessage` | `service` (`iMessage`, `SMS`, `RCS`), delivered and read marks, `edited` |
| `whatsapp` | none yet |
| `linkedin` | `subject` (an InMail has one) |

The same shape holds in three places:

- **Code**: `models/message.py` has the common type and one detail type per
  channel. The existing `Message` TypedDict, which is an email, becomes the
  email case of it; the classifier, sweep and handlers keep working on that
  case.
- **API**: a message is a union discriminated by `channel`: the common
  fields plus the one block named after its channel. A conversation and a
  send are the same for every type.
- **Storage**: below.

The rule for a feature is: if it makes sense for every type it lives on the
common routes and is built once (read, list by handle, search, send, cancel,
events, conversations). If it makes sense for one type it lives on that
type's routes (email's drafts, attachments, reply-all, live mailbox search,
labels, redirect links). A common feature a type cannot support answers 422
with the reason, never silently differently.

### Storage

Every type goes in the existing `messages` table (call). It was built for this: it
has a `source` column and a `UNIQUE (source, external_id)` key, and the
architecture doc planned other channels into it. `source` is the channel:
`email` rows stay as they are, new rows are `imessage`, `whatsapp` or
`linkedin`.

New columns on `messages`, all nullable so email rows are untouched:

| Column | Meaning |
|---|---|
| `direction` | `in` or `out`. Existing email rows, all inbound, are set to `in` by the migration. |
| `conversation_id` | The conversation the message belongs to. |
| `has_attachments` | True when the message carried files. |
| `kind` | `text`, `reaction` (a tapback or emoji reaction), `system` (a group rename, someone joined). Null means `text`. |
| `send_id` | The queued send this outbound message was matched to, if any. |
| `ingested_at` | When inbox stored it. |

`sender` holds the sender's handle (the owner's own for `out`), `body` the
text, `received_at` the time the message was sent or received, `external_id`
the channel's own id (the iMessage GUID, the WhatsApp message id), `raw` only
non-text metadata (attachment types, edit and unsend marks), never a second
copy of the text. Fields of one type only (the tables above) go in a
`details` JSON column with a typed model per channel (call), except email's
`subject` and `thread_id`, which are columns already.

New table `conversations`:

| Column | Meaning |
|---|---|
| `id` | UUID. |
| `source` | `email`, `imessage`, `whatsapp` or `linkedin`. |
| `external_id` | The chat's own id (chat GUID, chat JID). Unique with `source`. |
| `kind` | `direct` or `group`. |
| `name` | A group's name; null for a direct chat. |
| `participants` | The other parties' handles, normalised (below). |
| `last_message_at` | Kept current on ingest. |

New table `sends` (the outbound queue; see "Sending").

New table `agent_state`: one row per channel with the Mac service's latest
heartbeat (`state`, `reason`, `sending`, `last_pass_at`, `detail`).

**Handles are normalised once, on ingest**: phone numbers to E.164, email
addresses lowercased, WhatsApp ids to the phone number when the bridge's
`whatsmeow_lid_map` gives one (the pipelines worker does this today). A
handle is stored as `tel:+15551234567`, `mailto:dana@example.com` or
`linkedin:dana-okafor` (the profile's slug) (call),
so a client can ask for a person's messages across channels with the same
strings. Existing email rows hold a bare address in `sender`; the builder
either rewrites them to handles in the migration or matches at query time,
as long as the API speaks handles for every type.

**Every existing reader of `messages` is audited** for an implicit "this is
email" assumption and given a `source = 'email'` filter where it has one:
`repo/messages.py::search_messages` (the `/search` `db` mode),
`scripts/bootstrap_labels.py`, and anything the audit finds. The email
pipeline, sweep and classifier must behave exactly as before; a test proves
the classifier's neighbours never include a text.

### Semantic search

Email search in inbox is not semantic today: `/search` is Outlook's keyword
search or a substring match on stored mail, and embeddings serve only the
classifier. So this is new for every channel.

- Every stored text of kind `text` with a non-empty body gets a row in
  `message_embeddings`, with `current_label` null forever.
- A text on its own is often too short to mean anything ("yes", "see you
  then"). The text embedded for a message is the message preceded by up to
  the three messages before it in the same conversation, within 30 minutes,
  each prefixed with `me:` or `them:` (call). The stored embedding is still
  one row per message, and a hit is still one message.
- Embedding runs off the request path. Ingest stores the rows and publishes
  their ids for embedding, in batches, by the processor code that already
  loads the model. `inbox-process` has a single Pub/Sub trigger on
  `inbox-messages`, so the builder chooses between an attribute on that topic
  (as `sentitems` is routed today) and a second function from the same source
  on a new topic.
- The classifier's neighbour query reads only labelled rows. With hundreds of
  thousands of unlabelled text embeddings in the same index it would get slow
  or return too few, so labelled rows get their own partial index and the
  classifier's query is checked against it. A message is searchable by
  keyword at once and by meaning within about a minute.
- The query is embedded in `inbox-api`, which loads the model lazily on the
  first search (the image already installs `sentence-transformers`). The
  builder sizes the service's memory for it and may instead put query
  embedding behind a small internal route on the function if the API's cold
  start suffers; the API contract does not change either way.
- Search covers stored email too, from the embeddings it already has.

### API

All under `inbox-api`, typed request and response models, behind Cloud Run
IAM as today. Times are aware UTC. Lists page with `before`/`after` cursors
on `received_at` and a `limit`.

**Read**

- `GET /conversations` — filter by `channel`, `handle`, `since`; newest
  first. Each has its participants, kind, name, last message time and count.
- `GET /conversations/{id}/messages` — a conversation's messages, newest
  first.
- `GET /messages` — messages with any of `handles` (repeatable), optionally
  narrowed by `channels`, `direction`, `after`, `before`, and `include_groups`
  (default false: only direct conversations). This is "everything between me
  and this person" for a client that knows the person's handles.
- `GET /messages/{id}` — one message with its conversation.
- `GET /messages/handles` and `GET /messages/handles/{handle}` — per handle
  and channel: message counts in and out, first and last message time. People
  shows these counts on a person today from its own tables.

**Search**

- `POST /messages/search` — `{query, mode, channels, handles, after, before,
  limit}`. `mode` is `semantic` (default), `keyword` (a case-insensitive
  match on the text) or `hybrid` (both, merged). Each result is a message
  with its conversation, a similarity score when semantic, and the two
  messages either side of it as context.
- The existing `POST /search` (Outlook's live search and the `db` mode) is
  unchanged.

**Send**

- `POST /messages/send` — `{channel, to | conversation_id, text, subject,
  idempotency_key, not_before, expires_at}`. `to` is a handle; `conversation_id` sends
  into an existing conversation (the only way to send to a group).
  `idempotency_key` is required: a repeat with the same key returns the first
  send and queues nothing. Answers 202 with the send (`id`, `status`).
  `expires_at` is optional and defaults to 24 hours after `not_before` (or
  after the request) (call): a send not claimed by then becomes `expired`
  and is never sent, so a text queued while the Mac was asleep for days does
  not go out late.
  - `imessage`, `whatsapp`, `linkedin`: queued for the Mac service.
  - `email`: the same contract, carried out by inbox itself through the
    existing Graph code. `subject` is required; an `email` block may add
    `cc`, `bcc`, `from_address` (an alias or shared mailbox, default
    `DEFAULT_FROM_ADDRESS`) and `in_reply_to` (a message id, for a threaded
    reply). With no `not_before` it is sent at once. With one it stays
    `queued` and cancellable until then, and a Cloud Task sends it at that
    time (call: inbox has no deferred work today, and this is what lets a
    client use one "send in ten seconds unless I cancel" for every type
    instead of keeping its own timer for email). Drafts for review and
    attachments stay on the `/emails` routes. Replies, drafts and attachments stay on the existing `/emails`
    routes.
- `GET /messages/sends/{id}` — status `queued`, `claimed`, `sent`, `failed`,
  `unknown`, `cancelled` or `expired`, a short fixed `reason`, and `message_id` once the
  sent message has been read back.
- `DELETE /messages/sends/{id}` — cancels a send still `queued` (409 once
  claimed).
- `GET /messages/senders` — per channel, the Mac service's state: `ok`,
  `paused`, `down` or `silent` (no heartbeat for 10 minutes), a reason,
  whether sending is on, and how many sends are waiting.

**Mac service routes** (`/agent/...`): `ingest`, `claim`, `report`, `touch`,
`heartbeat`. These alone check the caller: the token's email must be the Mac
service's own service account (call), because Cloud Run IAM cannot separate
"may read messages" from "may claim sends" on one service.

### Sending

The `sends` table: `id`, `channel`, `to_handle` or `conversation_id`, `text`,
`subject`, `idempotency_key` (unique), `requested_by` (the caller's identity
from its token), `not_before`, `expires_at`, `status`, `reason`, `claim_token`,
`claimed_at`, `sent_at`, `external_id`, `message_id`, timestamps.

The life of a text send, carried over from the pipelines worker because it is
what makes "never sent twice" true:

1. The Mac service claims queued sends each pass (`claim`: at most a few per
   channel, each with a fresh `claim_token`).
2. It writes the claim to its local state file **before** handing the text to
   the channel.
3. It sends: iMessage through Messages with `osascript` (text passed as an
   argument, never spliced into the script), then reads `chat.db` back to
   confirm; WhatsApp through the bridge's local send API.
4. It writes the outcome to its state file **before** reporting, then
   reports `sent` (with the channel's message id), `failed` (a fixed reason)
   or `unknown`.
5. After a crash, recovery reports what the state file holds and never
   re-sends. A claim with no report for 15 minutes is marked `unknown`
   (`worker did not report`) by inbox; `touch` restarts that clock during a
   slow send. `inbox-api` scales to zero, so this sweep and the expiry of
   old queued sends run from a Cloud Scheduler job every 5 minutes.

`unknown` is terminal. Nothing in inbox or the Mac service retries it; the
caller decides, normally by asking its owner.

Failure reasons are a fixed list (`conversation not found in Messages`, `no
Automation permission`, `Messages not responding`, `bad recipient`, `empty
message`, `bridge down`, `not handed to Messages`, ...), mapped from the
channel's error. The raw error string is never stored or forwarded.

When the reader later sees the outbound message, ingest matches it to its
send by the channel's message id (or, when the channel gave none, by
conversation, exact text and a 15-minute window; the WhatsApp bridge's send
API returns no id, so WhatsApp always matches this way) and sets `send_id` on the
message and `message_id` on the send.

**Guards** (call): sending is off unless the Mac service runs with
`INBOX_AGENT_SEND=1`, and a per-channel ceiling (default 50 sends in any
rolling hour, the owner's number; `INBOX_AGENT_SEND_CEILING`). The ceiling is a rate limit, not a
breaker: it is checked before claiming, so at the ceiling nothing more is
claimed, the rest stay `queued` and go out as the hour rolls on, and the
channel reads `paused`, `ceiling` until then. Nothing already claimed is
affected. A large legitimate batch (pipelines' party invites) is slowed, not
stopped; a runaway client is held to the ceiling and visible in `GET
/messages/senders`. One API that any authorised service can use to text the
owner's contacts needs a stop that does not depend on every client being
correct.

### Email at parity

What changes for email, and what does not.

- **Sent mail is stored.** `handlers/sent.py` today publishes `email_sent`
  and stores nothing. It now also stores the message (`direction` `out`,
  recipients in its details) and embeds it. Sent mail is never classified,
  tagged, filed or pushed to the phone.
- **Email has conversations.** A `conversations` row per Outlook
  conversation id, participants the addresses on its messages.
- **The generic events are published for email too**: `message_received` and
  `message_sent` on `message-events`. The existing `email-events`
  (`email_classified`, `label_applied`, `email_sent`, `email_bounced`) are
  unchanged; tasks, schedule, people and pipelines depend on them, and they
  carry what only email has.
- **A sent email is matched to its send** by the Graph id the send recorded,
  as a text is matched by the channel's id.
- **History is backfilled** from the primary mailbox through Graph, both
  directions, every folder but Drafts and Deleted Items (call), as iMessage's
  is from `chat.db`. Backfilled mail is stored and embedded only: nothing is
  classified, tagged, moved or announced, and mail already stored is left as
  it is.
- **Reading by id works both ways.** `GET /messages/{id}` takes inbox's id;
  the existing `/emails/{graph id}` stays for the live copy and attachments.
- **Unchanged**: the classification pipeline, tags, the morning sweep,
  grooming, ntfy, the redirector, the `/emails` routes, `/search`, and the
  human-label invariant on embeddings.

### LinkedIn

LinkedIn has no local database and no message ids. Everything goes through
one signed-in headless browser (the third-party `mcp-server-linkedin`, pinned,
run as a shared daemon with its session in `~/.linkedin-mcp/`), and LinkedIn
restricts accounts that look automated. So this channel differs from the
other two in four ways.

**Reading is paced, and parsed by a model.** Carried over from the pipelines
worker (`channels/linkedin.ts`) and service (`services/ai/linkedin_extract.py`,
`services/worker.py::linkedin_inbox`, `linkedin_thread`):

- At most one read per interval (default 30 minutes), weekdays 08:00 to 19:00
  Pacific only.
- A read fetches the inbox list (which marks nothing read) and posts its page
  text to inbox. Inbox extracts the conversations and answers which ones have
  news: a latest message it has not stored. This is every conversation, not
  only people a client watches (the owner's decision), so it includes
  recruiters and sales messages.
- The Mac service opens at most 5 of those threads per read (call: today's
  number), newest first, and posts each one's page text. The rest wait for
  the next read. Inbox extracts the messages with Claude Haiku and stores
  them; each call is counted (tokens, cost), never its text.
- With no message ids, a LinkedIn message is a duplicate of a stored one in
  the same conversation with the same direction and normalised text on the
  same owner-local day. This is the pipelines migration's rule.
- `auth_required` or `browser_unavailable` is `down`; `rate_limited` and
  `browser_busy` end the read and the channel reads `paused` until the next.

**Sending is paced by LinkedIn's rules, not the hourly ceiling.** People's
queue rules move into inbox unchanged (`services/linkedin_pacing.py`,
`linkedin_result.py`, `linkedin_outbox.py`): one send per pass at most,
weekdays 08:00 to 19:00 Pacific, a random gap of 3 to 8 minutes, at most 50 a
day and 250 a week, ramping from 30 a day over the first 14 days. A queued
LinkedIn send therefore waits for its turn, and `expires_at` for this channel
defaults to 7 days (call), not 24 hours, since a send queued on Friday
evening legitimately goes out on Monday. A send with a `conversation_id`
replies in that thread; one with a handle sends to the profile and, when
LinkedIn cannot resolve the recipient and exactly one thread exists, replies
there once, as people's sender does. The result mapping never retries an
unknown outcome, and a result that suggests the account is in trouble pauses
the channel until the owner resumes it: `inbox-agent resume linkedin`.

**There must be exactly one LinkedIn sender.** Two pacers would together
exceed the limits. Until the people project retires
`cloud.drolet.people.linkedin-sender`, inbox's LinkedIn sending stays off
(`INBOX_AGENT_SEND_LINKEDIN` unset) and LinkedIn messages keep going through
people's queue. Turning inbox's on and people's off is one step in the
people project's runbook. Reading has no such conflict with pipelines'
worker beyond sharing the browser, which the daemon already serialises; the
pipelines worker's own LinkedIn reading is switched off when inbox's is
switched on, so the inbox list is not fetched twice.

**History comes from LinkedIn's data export.** The browser cannot page back
through years of threads safely. `inbox-agent backfill --channel linkedin
--export <dir or zip>` parses the export with people's code
(`services/linkedin_export.py`, the messages part only) and ingests it with
`backfill: true`. The owner requests a fresh export from LinkedIn first.

The pinned server version moves with people's and pipelines' pins while they
still use it; a test checks they match, as people's does today.

### Events

A new topic `message-events` (call: not `email-events`, so tasks, schedule
and people are not woken for every text). Ids and facts only, never text or
a name. An event does carry the other party's handle (call): without it
every subscriber would fetch every text the owner receives just to learn it
is not about anyone it knows. The topic is private to the project, and
`email-events` already carries sender addresses.

| Event | When | Payload |
|---|---|---|
| `message_received` | An inbound message is stored. | `message_id`, `channel`, `conversation_id`, `conversation_kind`, `handle` (the sender), `occurred_at` |
| `message_sent` | An outbound message is stored, whoever sent it. | the same, with `handle` the recipient for a direct chat, and `send_id` when it matched a queued send |
| `message_send_finished` | A send reaches `sent`, `failed`, `unknown`, `cancelled` or `expired`. | `send_id`, `channel`, `status`, `reason`, `idempotency_key` |

A subscriber fetches the text with `GET /messages/{id}`. Events are published
only for messages ingested live; a backfill publishes none.

### The Mac service

In macOS terms this is a **launchd agent**: a per-user background job that
launchd starts at login and restarts if it exits. It is an agent and not a
daemon because a daemon runs as root outside the login session, where it
could neither read the owner's `chat.db` nor drive Messages. This document
calls it "the Mac service"; its program is `inbox-agent`, which is also an
ordinary command-line tool when run by hand (`--once`, `status`,
`backfill`).

A Python package in the inbox repo, `agent/` (call), with its own small
dependency set (no torch, no database driver): it talks to inbox only through
the API. It runs from its own virtualenv, unpackaged. Beside it is a native
helper.

**The helper** (`agent/helper/`, Swift, one source file, call) does exactly
two things and nothing else:

- `read`: return rows of `chat.db` after a given ROWID, as JSON lines, raw
  (the `attributedBody` blob included, undecoded). Read-only; it takes no SQL
  from its caller.
- `send`: hand one text to Messages for a handle or a chat, and answer what
  Messages said.

It has no network access, reads no configuration, and logs nothing. It is
built once with the system toolchain, ad-hoc signed and installed at a fixed
path outside the repo checkout. Full Disk Access and Automation (for
Messages) are granted to it by hand, once. It is rebuilt only when one of
those two operations has to change, and the runbook says a rebuild means
granting again. The Python service decodes, normalises, keeps cursors and
does everything else.

How the helper is started so that macOS attributes the access to it, and not
to the Python process that asked, is the first thing the plan settles (see
"Risks"). The requirement is fixed whichever way it comes out: the grants sit
on the helper's binary, they survive an update of the Python service, and no
shared interpreter is ever granted anything.

- **Commands**: `inbox-agent run [--once] [--dry-run] [--channels ...]`,
  `inbox-agent status`, `inbox-agent backfill --channel ...`, and an install
  script in the style of `pipelines/scripts/install-worker.sh` (`--print`,
  `--install`, `--uninstall`; launchd agent `cloud.drolet.inbox.agent`).
- **A pass, every 120 seconds**: for each channel, read what is new since the
  cursor, post it to `/agent/ingest` in batches, save the cursor; then claim
  and send; then heartbeat. One lock file keeps it to one instance.
- **iMessage**: reads through the helper, never marks anything read, and
  sends through the helper, then reads back to confirm. The row handling, the
  `attributedBody` decoding and the send confirmation are moved from the
  people repo's `clients/imessage_local.py`, `services/imessage_export.py`,
  `services/imessage_live.py` and `clients/imessage_send.py`, with their
  tests; the SQL and the AppleScript themselves are rewritten in the helper.
  People keeps its copies until its own project deletes them. When a grant is
  missing the channel reads `down` with a fixed reason (`no Full Disk
  Access`, `no Automation permission`).
- **LinkedIn**: see "LinkedIn" above. It needs no permission from the
  helper.
- **WhatsApp**: reads the bridge's `messages.db` and `whatsapp.db` read-only,
  sends through `127.0.0.1:18765`; a closed port is `down`, `bridge down`.
  Carried over from `pipelines/client/packages/worker/src/channels/whatsapp.ts`.
- **State**: `<config dir>/agent-state.json` with cursors and in-flight
  sends, written before every send and every report.
- **Auth**: an identity token for `inbox-api` as a dedicated service account,
  `inbox-agent@`, from a key file readable only by the owner (call: launchd
  has no interactive `gcloud` session to borrow). Terraform creates the
  account, lets it invoke `inbox-api`, and nothing else.
- **Logs**: JSON lines of ids, counts and outcome words.
- **Tests** use a fake helper (a script that answers from a temporary SQLite
  `chat.db`), a temporary bridge store and a fake API; the helper's own tests
  run its `read` against a temporary database and never call `send`; a guard refuses the real ones under test, as the
  pipelines worker's does.

### Backfill

- **iMessage**: `inbox-agent backfill --channel imessage` reads all of
  `chat.db` from the start, through the same ingest route with `backfill:
  true` (stored and embedded, no events).
- **WhatsApp**: the bridge only has what WhatsApp synced to the linked
  device. The full history is in the WhatsApp Mac app's own database, which
  the people repo imports today (`clients/whatsapp_local.py`,
  `services/whatsapp_export.py`). The backfill reads that database with
  people's code, moved as the iMessage code is (call). A message present in
  both sources must be one row: the builder verifies that the two carry the
  same WhatsApp message id and keys on it; if they do not, the fallback is
  the rule the pipelines migration used (same conversation, direction and
  normalised text within two minutes).
- Backfills are repeatable; a second run stores nothing new.

### What the clients need

Not built here, but the API above is shaped by it:

- **Job-search**: `POST /messages/send` with an idempotency key, `GET
  /messages/sends/{id}`.
- **People**: the read and search routes for its text-message skills, send
  for `staging-text-message`, and the per-handle counts.
- **Pipelines**: `message_received` and `message_sent` with the handle, so it
  can tell whether the message concerns someone in a funnel without a fetch;
  `GET /messages?handles=` for the history its writer and its screens show;
  send with an idempotency key, cancel for its undo, `message_send_finished`
  and `send_id` on the read-back so it can mark its draft sent; `GET
  /messages/senders` for its `sender:<channel>` queue items.

### Claude Code skills

Inbox already has `searching-inbox-emails`, `fetching-inbox-email` and
`sending-inbox-email`. The people repo has the equivalents for the other
channels: `checking-text-messages` (the only one linked today),
`staging-text-message`, `checking-linkedin-messages`,
`staging-linkedin-message`, and `importing-imessage`, `importing-whatsapp`,
`importing-linkedin`. They belong with the messages, so this project adds
three skills to inbox (call), in the style of the email ones and calling the
new API:

- `searching-messages`: find messages by meaning, keyword, person's handle,
  channel or date, and list recent conversations ("did X text me back", "any
  new LinkedIn messages", "what did X say on WhatsApp").
- `fetching-conversation`: read one conversation or everything with one
  handle across channels.
- `sending-message`: write a text, WhatsApp or LinkedIn message, show the
  exact text, and queue it only after the owner approves that text in the
  conversation; then report the send's status.

The three new skills cover every type, email included, for what is common.
The email skills stay for what only email has (shared mailboxes and groups,
drafts for review, attachments, reply-all), and the builder words the
triggers so the two sets do not compete. `checking-text-messages` and the new
skills share triggers and must not be linked together: the runbook unlinks
people's when inbox's are linked, after the backfill. People's project
deletes its seven; the import skills have no successor because the Mac
service and its backfill replace them. A skill resolves a person to handles
through `people-api`, as the email skills' callers do today.

### Observability

`inbox.*` instruments for messages ingested (by channel and direction), sends
by outcome, embed lag, and the Mac service's last pass age. Labels are
channels, directions, outcomes and fixed reasons only.

### Rollout

1. Schema, API and the embed route deploy with nothing calling them. Email
   moves onto the model here: the migration, sent mail stored, the generic
   events, then the mailbox backfill. Nothing on the Mac is needed for this
   step.
2. The Mac service runs read-only (`INBOX_AGENT_SEND` unset) beside the
   pipelines worker. Both read; nothing is double-sent because inbox has no
   sends queued.
3. Backfill.
4. Sending is turned on for iMessage and WhatsApp when the first client
   (job-search) is ready.
5. LinkedIn reading is turned on, and the pipelines worker's turned off, once
   iMessage and WhatsApp have run cleanly for a few days. LinkedIn sending
   waits for the people project (above).

Running beside the pipelines worker is safe for reading. For sending, the two
never send the same message: each sends only what its own service queued.

## Risks

- **How macOS attributes the helper's access.** Unverified. macOS charges a
  file or Automation access to the "responsible" process, which for a child
  process is normally whatever launchd started. So a helper that the Python
  service merely spawns may be judged as Python. The plan starts with a
  throwaway build that tries, under launchd: the helper as the job's own
  program which then starts the service; the service spawning a helper that
  disclaims its parent; and the helper as a second launchd job the service
  talks to over a local socket. The first one that keeps the grant on the
  helper alone and survives a service update is used. It also confirms that
  an ad-hoc signed helper keeps its grants across reboots while unchanged.
- **All of the owner's texts in Cloud SQL.** This is the point of the
  project, and it widens what a database compromise or an over-broad invoker
  grant exposes. Invokers of `inbox-api` are listed in Terraform one by one,
  as now.
- **LinkedIn restricting the account.** Reading every conversation opens
  more pages than reading only pipeline people. The caps above are today's,
  which have been safe; the builder does not raise them, and the read backs
  off for a day after `rate_limited`.
- **Claude in the ingest path for LinkedIn.** The extraction needs the
  Anthropic key where it runs; today only the processor function has it. The
  builder runs extraction there or gives `inbox-api` the secret.
- **The email pipeline is live.** Changing the table and the `Message` type
  under a running classifier is the riskiest part of the cloud side. The
  migration only adds columns and backfills them; the email tests run
  unchanged before any new channel is added.
- **Embedding volume.** A full history across four types may be several
  hundred thousand messages. The embed route works in batches and the backfill can run for
  hours without blocking live reads.
- **WhatsApp ids across the two sources** (above).

## Left to the builder

- Exact column types, indexes and the migration.
- Batch sizes, the claim limit per pass, timeouts.
- How edits and unsends of an iMessage update a stored row.
- Whether `hybrid` search merges by rank or by score.
- The module split inside `agent/`.
- The runbook (`docs/runbooks/agent.md`): install, grant the permissions,
  backfill, turn sending on, what each sender state means.
- Updating `CLAUDE.md` and `README.md`, which today say inbox owns mail only.
