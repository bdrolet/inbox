CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS messages (
    id           UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    source       TEXT        NOT NULL,
    external_id  TEXT        NOT NULL,
    sender       TEXT        NOT NULL,
    sender_display TEXT,
    subject      TEXT,
    body         TEXT,
    received_at  TIMESTAMPTZ NOT NULL,
    thread_id    TEXT,
    raw          JSONB,
    UNIQUE (source, external_id)
);

CREATE TABLE IF NOT EXISTS message_embeddings (
    message_id        UUID PRIMARY KEY REFERENCES messages(id) ON DELETE CASCADE,
    embedding         vector(384)  NOT NULL,
    current_label     TEXT,        -- NULL until human confirms or corrects; never set by LLM
    current_importance TEXT,       -- NULL until human confirms or corrects; never set by LLM
    updated_at        TIMESTAMPTZ  DEFAULT now()
);
CREATE INDEX IF NOT EXISTS message_embeddings_hnsw
    ON message_embeddings USING hnsw (embedding vector_cosine_ops);

-- Add current_importance to existing deployments (no-op if already present)
ALTER TABLE message_embeddings ADD COLUMN IF NOT EXISTS current_importance TEXT;

CREATE TABLE IF NOT EXISTS classifications (
    id             UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    message_id     UUID        NOT NULL REFERENCES messages(id) ON DELETE CASCADE,
    category       TEXT        NOT NULL,
    importance     TEXT,                -- 'P0'|'P1'|'P2'|'P3'; NULL for human-assigned rows
    confidence     FLOAT,
    alternatives   JSONB,
    tags           TEXT[],
    reasoning      TEXT,
    model          TEXT,
    prompt_version TEXT,
    source         TEXT        NOT NULL, -- 'llm' | 'human_correction' | 'human_confirmation'
    created_at     TIMESTAMPTZ DEFAULT now()
);
CREATE INDEX IF NOT EXISTS classifications_message_id
    ON classifications (message_id, created_at DESC);

-- Add importance to existing deployments (no-op if already present)
ALTER TABLE classifications ADD COLUMN IF NOT EXISTS importance TEXT;

CREATE TABLE IF NOT EXISTS tags (
    name        TEXT PRIMARY KEY,
    description TEXT,
    created_at  TIMESTAMPTZ DEFAULT now()
);

-- asana_tag_cache moved to the tasks repo's own database (github.com/bdrolet/tasks)
-- with the tasks-service extraction. Drop from live installs once confirmed idle:
--   DROP TABLE IF EXISTS asana_tag_cache;

-- calendar_invites moved to the schedule service (schedule owns calendar logic).
-- Drop from live installs once confirmed idle:
--   DROP TABLE IF EXISTS calendar_invites;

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
    embed_requested_at TIMESTAMPTZ,       -- when its embedding job was published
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
