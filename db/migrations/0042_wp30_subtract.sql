-- 0042_wp30_subtract.sql (WP-30): seller questions, killed ideas and the monthly memo.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
-- No shared table changes. All four tables are insert-only for the app role.
-- No role attributes are named, so it runs on Supabase as it does on Docker.

CREATE TABLE sales_entry (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  kind text NOT NULL CHECK (kind IN ('question', 'loss')),
  text text NOT NULL CHECK (length(text) BETWEEN 3 AND 500),
  language text NOT NULL CHECK (language IN ('en', 'it', 'ta')),
  lead_id uuid,
  outcome_id uuid,
  loss_reason text,
  source_id uuid,
  logged_by uuid NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, outcome_id),
  FOREIGN KEY (tenant_id, lead_id) REFERENCES lead (tenant_id, id),
  FOREIGN KEY (tenant_id, outcome_id) REFERENCES outcome (tenant_id, id),
  FOREIGN KEY (tenant_id, source_id) REFERENCES source (tenant_id, id),
  FOREIGN KEY (tenant_id, logged_by) REFERENCES app_user (tenant_id, id),
  CHECK ((kind = 'loss') = (outcome_id IS NOT NULL AND loss_reason IS NOT NULL)),
  CHECK (kind = 'loss' OR (outcome_id IS NULL AND loss_reason IS NULL))
);
SELECT app_enable_tenant_rls('sales_entry');

CREATE TABLE subtract_idea (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  group_key text NOT NULL CHECK (length(group_key) BETWEEN 1 AND 80),
  idea_id uuid NOT NULL,
  evidence_ids jsonb NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, group_key),
  FOREIGN KEY (tenant_id, idea_id) REFERENCES idea (tenant_id, id)
);
SELECT app_enable_tenant_rls('subtract_idea');

CREATE TABLE graveyard_entry (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  idea_id uuid NOT NULL,
  reason text NOT NULL CHECK (length(reason) BETWEEN 3 AND 400),
  killed_by uuid NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, idea_id),
  FOREIGN KEY (tenant_id, idea_id) REFERENCES idea (tenant_id, id),
  FOREIGN KEY (tenant_id, killed_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('graveyard_entry');

CREATE TABLE subtract_memo (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  period text NOT NULL CHECK (period ~ '^\d{4}-\d{2}$'),
  body jsonb NOT NULL,
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, period)
);
SELECT app_enable_tenant_rls('subtract_memo');

REVOKE UPDATE, DELETE, TRUNCATE ON sales_entry, subtract_idea, graveyard_entry, subtract_memo FROM cortex_app;
