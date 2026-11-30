-- 0045_wp21_reports.sql (WP-21): the public receipts page's one table.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
--
-- report_receipt  one figure a person may show the public: label, value, sample size and method,
--                 nothing else. A row is private (draft) until a person approves it and a person
--                 publishes it. The page renderer reads only these columns, never a lead,
--                 contact or message row. content_sha256 binds the approval to the exact text.
-- Calls app_enable_tenant_rls. No role attributes are named, so it runs on Supabase as on Docker.

CREATE TABLE report_receipt (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  period text NOT NULL CHECK (period ~ '^\d{4}-\d{2}$'),
  target text NOT NULL CHECK (target ~ '^T[1-8]$'),
  label text NOT NULL CHECK (length(label) BETWEEN 1 AND 120),
  value_text text NOT NULL CHECK (length(value_text) BETWEEN 1 AND 120),
  sample_size integer NOT NULL CHECK (sample_size >= 0),
  method text NOT NULL CHECK (length(method) BETWEEN 1 AND 400),
  verdict text NOT NULL CHECK (verdict IN ('missed', 'met', 'no_goal', 'not_enough_data')),
  note text CHECK (note IS NULL OR length(note) <= 300),
  state text NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'approved', 'published', 'withdrawn')),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  approved_by uuid,
  approved_at timestamptz,
  published_by uuid,
  published_at timestamptz,
  withdrawn_by uuid,
  withdrawn_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, period, target),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id),
  FOREIGN KEY (tenant_id, published_by) REFERENCES app_user (tenant_id, id),
  FOREIGN KEY (tenant_id, withdrawn_by) REFERENCES app_user (tenant_id, id),
  CHECK ((approved_by IS NULL) = (approved_at IS NULL)),
  CHECK ((published_by IS NULL) = (published_at IS NULL)),
  CHECK ((withdrawn_by IS NULL) = (withdrawn_at IS NULL)),
  CHECK (state <> 'draft' OR (approved_by IS NULL AND published_by IS NULL)),
  CHECK (state <> 'approved' OR (approved_by IS NOT NULL AND published_by IS NULL)),
  CHECK (state <> 'published' OR (approved_by IS NOT NULL AND published_by IS NOT NULL)),
  CHECK (state <> 'withdrawn' OR withdrawn_by IS NOT NULL)
);
SELECT app_enable_tenant_rls('report_receipt');
