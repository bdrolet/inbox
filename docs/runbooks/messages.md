# Runbook: stored messages (iMessage, WhatsApp, LinkedIn)

Plan 1 of unified messages: `inbox-api` stores what the Mac agent posts and serves it back. Design: `docs/superpowers/specs/2026-12-15-unified-messages-design.md`. Nothing is ingested until Plan 3's agent runs.

## Who may call what

Cloud Run IAM decides who may invoke `inbox-api` at all (`api_invoker_users`, plus the agent's account). On top of that, three lists, each a comma-separated environment variable of bare emails (no `user:` prefix, case ignored), read on every call:

| List | Routes | Terraform |
|---|---|---|
| `MESSAGES_READERS` | `GET /messages`, `GET /messages/{id}`, `POST /messages/search`, `/conversations`, `/handles`, `GET /senders` | `api_invoker_users` plus `messages_readers` |
| `MESSAGES_SENDERS` | the send routes (Plan 2; none yet) | `api_invoker_users` plus `messages_senders` |
| `MESSAGES_AGENTS` | `POST /agent/ingest`, `POST /agent/heartbeat` | the `inbox-agent` service account only |

On Cloud Run the check fails closed: an identity on no list gets 403 `not allowed`. Locally (`K_SERVICE` unset) nothing is checked. The caller is read from `X-Serverless-Authorization` when present, else `Authorization`.

To add an identity, put its bare email in `messages_readers` or `messages_senders` (for example `messages_readers = ["dana@example.com"]` in `terraform.tfvars`) and apply. This matters for other services' accounts: an identity that may invoke `inbox-api` but is on no list (a service account that calls `/search`, say) gets 403 on the message routes until it is added.

The app's own request log carries the method, the route template, the status and the caller, never a path or query string. uvicorn's access log, which would print both, is off (`--no-access-log` in the image's start command; `inbox-redirect` runs the same image with its own `args` in Terraform, which this does not change). Cloud Run's platform request log does record full URLs, so a handle used in a query string or path (`GET /messages?handle=tel:%2B15555550101`) appears there: treat that log as sensitive.

## Events hold message text

Each new stored message is published to the `message-events` topic with its text (cut at 10,000 characters, `truncated` says so). Anyone who can subscribe can read messages. Add each subscription and its dead-letter topic one by one in Terraform; never grant on the topic or project by wildcard. Embed jobs go to `inbox-messages` (attribute `job=embed`) and carry only ids.

## Deploy order

1. Schema first. It is additive and repeatable, and the running code ignores the new tables:
   ```bash
   CLOUD_SQL_CONNECTION_NAME=bens-project-462804:us-central1:inbox \
     POSTGRES_USER=inbox POSTGRES_PASSWORD=<db_password> POSTGRES_DB=app \
     python scripts/migrate_db.py
   ```
   Check that `conversations`, `conversation_messages`, `conversation_message_embeddings` and `agent_state` exist and that `SELECT count(*) FROM messages` has not changed.
2. Merge. Merging to `main` runs `terraform apply -auto-approve` (any `terraform/**` change) and rolls `inbox-process`; `deploy-api.yml` rolls `inbox-api`. Review the plan first (`/terraform-plan`). A plan from a local checkout always shows the function-source changes and a few drift changes unrelated to this one; look for destroys. If the image lands before the apply, the new routes answer 403 until the lists arrive, and nothing calls them yet.
3. Watch both workflows to green. If the first apply fails with a permission error on a secret (Cloud Run created the revision before the Grafana secret grant landed), re-run the deploy workflow (`deploy.yml`); the grant is in place by then.

Then, as the owner's identity: `GET /senders` is 200; `GET /messages` is 422 (no handle); `GET /messages?handle=tel:%2B15555550101` is 200 with an empty list; `POST /messages/search` with `{"query": "invoice"}` is 200 (the first call may take several seconds while the model loads); `POST /agent/ingest` is 403; `POST /search` and `GET /emails/{id}` behave as before.

## Reading `GET /senders`

One entry per channel (`imessage`, `whatsapp`, `linkedin`, `email`) with `state`, `reason`, `sending`, `waiting` and `last_read_at`.

- A chat channel with no heartbeat row is `silent`, reason `no heartbeat`. Until Plan 3's agent runs, expect exactly that for all three, and `email` `ok`.
- A channel whose last heartbeat is older than 10 minutes is `silent`, `no heartbeat`: the agent or the Mac is off.
- Otherwise `state` is what the agent reported: `ok`, `paused` or `down`, with its `reason`.
- `email` is `ok` while Graph sign-in works, else `down` with `graph sign-in failing`.
- `waiting` is 0 until Plan 2 adds the send queue.

## Known limits in Plan 1

- Email through the common routes is partial. `POST /messages/search` covers received mail the classifier stored; `GET /messages?channel=email` and `GET /messages/{id}` for an email id answer 422 `email is not served by this route yet` until Plan 2.
- A failed publish on ingest answers 503 `publish failed`. The agent posts the batch again; `announced_at` and `embed_requested_at` on `conversation_messages` ensure only what is still owed is announced or queued for embedding.
- `inbox-api` has 2Gi because the embedding model is baked into its image (`HF_HUB_OFFLINE=1`).
- `openapi.json` is committed; change a route, then run `python scripts/export_openapi.py` (CI runs it with `--check`).
