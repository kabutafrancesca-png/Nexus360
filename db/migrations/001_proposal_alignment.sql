-- =====================================================================
-- Migration 001 — proposal alignment (PostgreSQL / Supabase)
--
-- Run ONCE against an existing database created from the earlier schema.sql.
-- New installs do not need this file: db/schema.sql already contains everything.
-- Supabase → SQL Editor → paste → Run.
--
-- SQLite users: delete db/nexus360_local.sqlite3 and run `python db/init_local.py`.
-- =====================================================================
BEGIN;

CREATE TYPE engagement_status AS ENUM ('scheduled','completed','cancelled');

-- Experiential Journey: scheduled vs completed engagements
ALTER TABLE engagement_events
  ADD COLUMN status       engagement_status NOT NULL DEFAULT 'completed',
  ADD COLUMN completed_at TIMESTAMPTZ;
UPDATE engagement_events SET completed_at = event_date WHERE completed_at IS NULL;

-- Cross-sell: model confidence, conversion tracking (ROI), rule that produced the recommendation
ALTER TABLE recommendations
  ADD COLUMN confidence     NUMERIC(5,2) NOT NULL DEFAULT 50,
  ADD COLUMN opportunity_id UUID REFERENCES opportunities(id),
  ADD COLUMN rule_key       TEXT;

-- Contracts: SLA terms, discount approval (field-level RBAC), PDF name, renewal chain
ALTER TABLE contracts
  ADD COLUMN sla_terms         TEXT,
  ADD COLUMN discount_pct      NUMERIC(5,2),
  ADD COLUMN discount_approved BOOLEAN NOT NULL DEFAULT FALSE,
  ADD COLUMN pdf_filename      TEXT,
  ADD COLUMN renewed_from_id   UUID REFERENCES contracts(id);

-- E-signature: expiry, decline reason, notification time
ALTER TABLE contract_signatories
  ADD COLUMN expires_at     TIMESTAMPTZ,
  ADD COLUMN decline_reason TEXT,
  ADD COLUMN notified_at    TIMESTAMPTZ;

-- Health / strategic score breakdowns; task origin
ALTER TABLE accounts ADD COLUMN score_detail JSONB NOT NULL DEFAULT '{}';
ALTER TABLE tasks    ADD COLUMN kind TEXT NOT NULL DEFAULT 'manual';

CREATE TABLE message_templates (
  id        SERIAL PRIMARY KEY,
  name      TEXT UNIQUE NOT NULL,
  channel   comm_channel NOT NULL CHECK (channel IN ('email','sms')),
  subject   TEXT,
  body      TEXT NOT NULL,
  is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE retention_policies (
  id           SERIAL PRIMARY KEY,
  entity_type  TEXT UNIQUE NOT NULL,
  retain_days  INT NOT NULL CHECK (retain_days >= 30),
  is_enabled   BOOLEAN NOT NULL DEFAULT FALSE,
  last_run_at  TIMESTAMPTZ,
  last_purged  INT NOT NULL DEFAULT 0
);
INSERT INTO retention_policies (entity_type, retain_days) VALUES
  ('communications', 730), ('notifications', 180), ('sync_logs', 365), ('tasks', 365);

CREATE TABLE app_settings (
  key        TEXT PRIMARY KEY,
  value      TEXT NOT NULL,
  updated_at TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- Immutable audit trail: reject UPDATE / DELETE at the database level
CREATE OR REPLACE FUNCTION audit_logs_immutable() RETURNS trigger AS $$
BEGIN RAISE EXCEPTION 'audit_logs is append-only'; END; $$ LANGUAGE plpgsql;
CREATE TRIGGER trg_audit_immutable BEFORE UPDATE OR DELETE ON audit_logs
  FOR EACH ROW EXECUTE FUNCTION audit_logs_immutable();

COMMIT;
-- After running: python db/seed.py   (only if you want the demo data), then `flask --app run jobs-run`.
