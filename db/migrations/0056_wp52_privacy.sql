-- 0056_wp52_privacy.sql (WP-52): privacy operations. Erasure requests, the erasure log, retention periods.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
--
-- Design choice, on record: a person's records are PSEUDONYMISED in place, never deleted. Other rows
-- reference them by id (the hash-chained audit log, approvals, billing lines, publications, bookings)
-- and several of those tables are append-only, so a delete would either be refused or break a chain.
-- The privacy service blanks the personal columns of the referenced row (name, email, phone, message
-- text, free-text answers, recipient strings) and keeps its id, its dates and its state. Nothing in
-- this migration changes a privilege or a trigger on an existing table.
--
-- The three tables below are insert-only (REVOKE plus a trigger, as in 0047). Whether a request is
-- still pending is read from whether an erasure_log row names it; there is no mutable state column.
-- None of them holds a name, an email address or a phone number. A subject is kept only as
-- subject_sha256, a salted SHA-256 of the normalised identifier: proof that an erasure happened,
-- without the personal data. It is not secret-keyed, so a guessable identifier can be confirmed
-- against it by someone who already holds a guess.

CREATE TABLE erasure_request (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  subject_kind text NOT NULL CHECK (subject_kind IN ('email', 'phone')),
  subject_sha256 text NOT NULL CHECK (subject_sha256 ~ '^[0-9a-f]{64}$'),
  preview_sha256 text NOT NULL CHECK (preview_sha256 ~ '^[0-9a-f]{64}$'),
  counts jsonb NOT NULL CHECK (jsonb_typeof(counts) = 'object'),
  requested_by uuid NOT NULL,
  requested_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, requested_by) REFERENCES app_user (tenant_id, id)
);
CREATE INDEX erasure_request_subject ON erasure_request (tenant_id, subject_sha256);
SELECT app_enable_tenant_rls('erasure_request');

CREATE TABLE erasure_log (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  origin text NOT NULL CHECK (origin IN ('request', 'retention')),
  request_id uuid,
  subject_kind text CHECK (subject_kind IN ('email', 'phone')),
  subject_sha256 text CHECK (subject_sha256 ~ '^[0-9a-f]{64}$'),
  data_kind text CHECK (data_kind IN ('lead', 'message', 'engage_item', 'newsletter_subscriber')),
  counts jsonb NOT NULL CHECK (jsonb_typeof(counts) = 'object'),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  approved_by uuid,
  erased_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, request_id),
  FOREIGN KEY (tenant_id, request_id) REFERENCES erasure_request (tenant_id, id),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id),
  CHECK (origin <> 'request' OR (request_id IS NOT NULL AND subject_kind IS NOT NULL
                                 AND subject_sha256 IS NOT NULL AND approved_by IS NOT NULL
                                 AND data_kind IS NULL)),
  CHECK (origin <> 'retention' OR (request_id IS NULL AND subject_kind IS NULL AND subject_sha256 IS NULL
                                   AND approved_by IS NULL AND data_kind IS NOT NULL))
);
SELECT app_enable_tenant_rls('erasure_log');

CREATE TABLE retention_policy (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  data_kind text NOT NULL CHECK (data_kind IN ('lead', 'message', 'engage_item', 'newsletter_subscriber')),
  days integer NOT NULL CHECK (days BETWEEN 30 AND 3650),
  set_by uuid NOT NULL,
  set_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, set_by) REFERENCES app_user (tenant_id, id)
);
CREATE INDEX retention_policy_kind ON retention_policy (tenant_id, data_kind, set_at);
SELECT app_enable_tenant_rls('retention_policy');

REVOKE UPDATE, DELETE, TRUNCATE ON erasure_request, erasure_log, retention_policy FROM cortex_app;

CREATE FUNCTION privacy_append_only() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION '% is append-only: % refused', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END
$$;
REVOKE ALL ON FUNCTION privacy_append_only() FROM PUBLIC;

CREATE TRIGGER erasure_request_append_only BEFORE UPDATE OR DELETE ON erasure_request
  FOR EACH ROW EXECUTE FUNCTION privacy_append_only();
CREATE TRIGGER erasure_request_no_truncate BEFORE TRUNCATE ON erasure_request
  FOR EACH STATEMENT EXECUTE FUNCTION privacy_append_only();
CREATE TRIGGER erasure_log_append_only BEFORE UPDATE OR DELETE ON erasure_log
  FOR EACH ROW EXECUTE FUNCTION privacy_append_only();
CREATE TRIGGER erasure_log_no_truncate BEFORE TRUNCATE ON erasure_log
  FOR EACH STATEMENT EXECUTE FUNCTION privacy_append_only();
CREATE TRIGGER retention_policy_append_only BEFORE UPDATE OR DELETE ON retention_policy
  FOR EACH ROW EXECUTE FUNCTION privacy_append_only();
CREATE TRIGGER retention_policy_no_truncate BEFORE TRUNCATE ON retention_policy
  FOR EACH STATEMENT EXECUTE FUNCTION privacy_append_only();
