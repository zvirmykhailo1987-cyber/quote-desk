-- SPDX-License-Identifier: MIT
-- Copyright (c) 2026 Mykhailo Zvir
CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS catalogue_vector (
  sku text PRIMARY KEY,
  embedding vector(512) NOT NULL
);
CREATE TABLE IF NOT EXISTS meta (key text PRIMARY KEY, value text NOT NULL);

-- one visitor of the demo, or the one real workspace ('main')
CREATE TABLE IF NOT EXISTS workspace (
  id text PRIMARY KEY,
  kind text NOT NULL CHECK (kind IN ('demo', 'main')),
  role text NOT NULL DEFAULT 'operatore' CHECK (role IN ('operatore', 'responsabile')),
  created_at timestamptz NOT NULL DEFAULT now(),
  last_seen timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE IF NOT EXISTS email (
  id text PRIMARY KEY,
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  key text NOT NULL,                       -- Message-ID, or a hash of the content: the same mail twice is one mail
  source text NOT NULL CHECK (source IN ('demo', 'incollata', 'file', 'cli')),
  sender text NOT NULL,
  subject text NOT NULL,
  sent_on date NOT NULL,
  customer_id text,
  parsed jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workspace, key)
);

CREATE TABLE IF NOT EXISTS run (
  id text PRIMARY KEY,
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  email_id text NOT NULL UNIQUE REFERENCES email(id) ON DELETE CASCADE,
  status text NOT NULL CHECK (status IN ('ricevuto', 'in_coda', 'in_corso', 'da_approvare', 'attesa_cliente', 'inviato', 'rifiutato', 'chiuso', 'errore')),
  lease_owner text,
  lease_until timestamptz,
  pending jsonb,                           -- a decision recorded but not yet given to the graph
  interrupt_id text,                       -- the interrupt the graph is waiting on
  view jsonb NOT NULL DEFAULT '{}',        -- what the pages show: reading, matches, quote
  error text,
  attempts int NOT NULL DEFAULT 0,
  recovered int NOT NULL DEFAULT 0,        -- times the run was taken over from a dead process
  created_at timestamptz NOT NULL DEFAULT now(),
  updated_at timestamptz NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS run_ws ON run (workspace, created_at DESC);
CREATE INDEX IF NOT EXISTS run_todo ON run (status, lease_until);

CREATE TABLE IF NOT EXISTS run_event (
  id bigserial PRIMARY KEY,
  run_id text NOT NULL REFERENCES run(id) ON DELETE CASCADE,
  graph text NOT NULL,
  node text NOT NULL,
  type text NOT NULL CHECK (type IN ('inizio', 'fine', 'errore', 'strumento', 'stato')),
  at timestamptz NOT NULL DEFAULT clock_timestamp(),
  ms double precision,
  tokens_in int NOT NULL DEFAULT 0,
  tokens_out int NOT NULL DEFAULT 0,
  cost_usd numeric(12, 6) NOT NULL DEFAULT 0,
  data jsonb NOT NULL DEFAULT '{}'
);
CREATE INDEX IF NOT EXISTS run_event_run ON run_event (run_id, id);

CREATE TABLE IF NOT EXISTS approval (
  id bigserial PRIMARY KEY,
  run_id text NOT NULL REFERENCES run(id) ON DELETE CASCADE,
  interrupt_id text NOT NULL,
  quote_hash text NOT NULL,
  action text NOT NULL,
  actor text NOT NULL,
  role text NOT NULL,
  data jsonb NOT NULL DEFAULT '{}',
  at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id, interrupt_id)            -- one decision per question the graph asked
);

CREATE TABLE IF NOT EXISTS outbox (
  id text PRIMARY KEY,
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  run_id text NOT NULL REFERENCES run(id) ON DELETE CASCADE,
  kind text NOT NULL CHECK (kind IN ('preventivo', 'domanda')),
  recipient text NOT NULL,
  subject text NOT NULL,
  body text NOT NULL,
  number text,
  quote jsonb,
  content_hash text NOT NULL,
  approved_by text NOT NULL,
  at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (run_id, kind, content_hash)      -- resuming after a crash cannot "send" twice
);

CREATE TABLE IF NOT EXISTS quote_number (workspace text PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE, last int NOT NULL);

CREATE TABLE IF NOT EXISTS memory_rule (
  id bigserial PRIMARY KEY,
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  customer_id text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('alias', 'default')),
  key text NOT NULL,
  value text NOT NULL,
  family text NOT NULL DEFAULT '',
  status text NOT NULL CHECK (status IN ('proposta', 'approvata', 'respinta', 'revocata')),
  evidence text NOT NULL DEFAULT '',
  run_id text,
  proposed_by text NOT NULL,
  decided_by text,
  uses int NOT NULL DEFAULT 0,
  created_at timestamptz NOT NULL DEFAULT now(),
  decided_at timestamptz,
  UNIQUE (workspace, customer_id, kind, key, value, family)
);

-- customers' answers to our questions: each is kept, and used at most once
CREATE TABLE IF NOT EXISTS reply (
  id text PRIMARY KEY,
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  run_id text NOT NULL REFERENCES run(id) ON DELETE CASCADE,
  key text NOT NULL,
  question text NOT NULL,                  -- the outbox message it answers
  sender text NOT NULL,
  parsed jsonb NOT NULL,
  used boolean NOT NULL,                   -- false: arrived when the run was not waiting for it; a person has to read it
  at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (workspace, key)
);
CREATE TABLE IF NOT EXISTS audit_head (workspace text PRIMARY KEY REFERENCES workspace(id) ON DELETE CASCADE, seq int NOT NULL, hash text NOT NULL);

-- append-only: a hash chain per workspace
CREATE TABLE IF NOT EXISTS audit (
  workspace text NOT NULL REFERENCES workspace(id) ON DELETE CASCADE,
  seq int NOT NULL,
  at timestamptz NOT NULL,
  actor text NOT NULL,
  action text NOT NULL,
  subject text NOT NULL,
  data jsonb NOT NULL,
  prev_hash text NOT NULL,
  hash text NOT NULL,
  PRIMARY KEY (workspace, seq)
);
CREATE OR REPLACE FUNCTION audit_is_append_only() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  -- the only delete allowed is the purge of a whole expired demo workspace, which names it
  IF TG_OP = 'DELETE' AND current_setting('quotedesk.purge', true) = OLD.workspace AND OLD.workspace LIKE 'demo-%' THEN
    RETURN OLD;
  END IF;
  RAISE EXCEPTION 'audit is append-only';
END $$;
DROP TRIGGER IF EXISTS audit_guard ON audit;
CREATE TRIGGER audit_guard BEFORE UPDATE OR DELETE ON audit FOR EACH ROW EXECUTE FUNCTION audit_is_append_only();
DROP TRIGGER IF EXISTS audit_no_truncate ON audit;
CREATE TRIGGER audit_no_truncate BEFORE TRUNCATE ON audit FOR EACH STATEMENT EXECUTE FUNCTION audit_is_append_only();

-- people of the real workspace; the demo has no accounts
CREATE TABLE IF NOT EXISTS app_user (
  name text PRIMARY KEY,
  role text NOT NULL CHECK (role IN ('operatore', 'responsabile')),
  salt bytea NOT NULL,
  hash bytea NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS login (
  token_hash text PRIMARY KEY,
  name text NOT NULL REFERENCES app_user(name) ON DELETE CASCADE,
  expires timestamptz NOT NULL
);
