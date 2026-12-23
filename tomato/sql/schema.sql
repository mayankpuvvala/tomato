CREATE EXTENSION IF NOT EXISTS vector;

CREATE TABLE IF NOT EXISTS teams (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  budget_inr NUMERIC(14,4) NOT NULL,
  token_budget BIGINT,
  routing_policy TEXT NOT NULL DEFAULT 'cheapest',
  routes JSONB NOT NULL DEFAULT '{}',
  allowed_models TEXT[] NOT NULL DEFAULT '{}',
  blocked_topics TEXT[] NOT NULL DEFAULT '{}',
  cache_enabled BOOLEAN NOT NULL DEFAULT TRUE,
  cache_threshold REAL NOT NULL,
  cache_ttl_s INT NOT NULL,
  shadow JSONB,
  ab JSONB,
  admin_token_hash TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS api_keys (
  id SERIAL PRIMARY KEY,
  team_id INT NOT NULL REFERENCES teams(id) ON DELETE CASCADE,
  key_hash TEXT NOT NULL UNIQUE,
  prefix TEXT NOT NULL,
  rpm INT NOT NULL,
  revoked BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
-- Billing ledger: written by the gateway itself, independent of best-effort traces.
CREATE TABLE IF NOT EXISTS usage_ledger (
  id BIGSERIAL PRIMARY KEY,
  request_id TEXT NOT NULL,
  team_id INT NOT NULL,
  key_id INT,
  provider TEXT NOT NULL,
  model TEXT NOT NULL,
  kind TEXT NOT NULL,
  prompt_tokens INT NOT NULL,
  completion_tokens INT NOT NULL,
  cost_micro_inr BIGINT NOT NULL,
  estimated BOOLEAN NOT NULL DEFAULT FALSE,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS usage_team_time ON usage_ledger (team_id, created_at);

CREATE TABLE IF NOT EXISTS prompts (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL UNIQUE,
  production_version INT NOT NULL DEFAULT 1,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS prompt_versions (
  prompt_id INT NOT NULL REFERENCES prompts(id) ON DELETE CASCADE,
  version INT NOT NULL,
  messages JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  PRIMARY KEY (prompt_id, version)
);
CREATE TABLE IF NOT EXISTS datasets (
  id SERIAL PRIMARY KEY,
  name TEXT NOT NULL,
  cases JSONB NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS eval_runs (
  id SERIAL PRIMARY KEY,
  dataset_id INT NOT NULL REFERENCES datasets(id),
  prompt_name TEXT NOT NULL,
  versions INT[] NOT NULL,
  models TEXT[] NOT NULL,
  snapshot JSONB NOT NULL,           -- dataset cases, prompt messages and prices at submit time
  status TEXT NOT NULL DEFAULT 'queued',
  summary JSONB,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now(),
  finished_at TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS eval_results (
  id BIGSERIAL PRIMARY KEY,
  run_id INT NOT NULL REFERENCES eval_runs(id) ON DELETE CASCADE,
  case_index INT NOT NULL,
  version INT NOT NULL,
  model TEXT NOT NULL,
  output TEXT,
  passed BOOLEAN NOT NULL,
  latency_ms REAL,
  cost_inr NUMERIC(14,6),
  error TEXT
);
-- NULL for cases that are not match=json_schema. ALTER so databases created earlier gain the column.
ALTER TABLE eval_results ADD COLUMN IF NOT EXISTS schema_valid BOOLEAN;
CREATE TABLE IF NOT EXISTS model_scores (
  model TEXT PRIMARY KEY,
  quality REAL NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE TABLE IF NOT EXISTS semantic_cache (
  id BIGSERIAL PRIMARY KEY,
  team_id INT NOT NULL,
  scope TEXT NOT NULL,
  query TEXT NOT NULL,
  embedding vector(768) NOT NULL,
  response JSONB NOT NULL,
  expires_at TIMESTAMPTZ NOT NULL,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
CREATE INDEX IF NOT EXISTS cache_scope ON semantic_cache (team_id, scope, expires_at);

CREATE TABLE IF NOT EXISTS traces (
  request_id TEXT PRIMARY KEY,
  team_id INT,
  correlation_id TEXT,
  created_at TIMESTAMPTZ NOT NULL,
  latency_ms REAL,
  cost_inr NUMERIC(14,6),
  status INT,
  cache_hit BOOLEAN,
  fallback BOOLEAN,
  data JSONB NOT NULL
);
CREATE INDEX IF NOT EXISTS traces_time ON traces (created_at DESC);
CREATE INDEX IF NOT EXISTS traces_team ON traces (team_id, created_at DESC);
CREATE INDEX IF NOT EXISTS traces_corr ON traces (correlation_id);
CREATE TABLE IF NOT EXISTS shadow_results (
  id BIGSERIAL PRIMARY KEY,
  team_id INT NOT NULL,
  request_id TEXT NOT NULL,
  primary_model TEXT, shadow_model TEXT,
  primary_output TEXT, shadow_output TEXT,
  primary_latency_ms REAL, shadow_latency_ms REAL,
  primary_cost_inr NUMERIC(14,6), shadow_cost_inr NUMERIC(14,6),
  similarity REAL,
  error TEXT,
  created_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
