-- 0050_wp31_counterfactual.sql (WP-31): the counterfactual quarter. A labelled simulation about a public company,
-- built only from public pages dated before a cut-off.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
--
-- counterfactual_run and counterfactual_evidence are insert-only. The address and text of a page are outside
-- text and sit only in untrusted_data. A link stores only a hash, expires within 14 days, and may be revoked:
-- revoked_at and revoked_by are the only columns the app role may change, once. Reuses forecast_append_only()
-- from 0033. No role attributes are named.

CREATE TABLE counterfactual_run (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  subject_host text NOT NULL CHECK (length(subject_host) <= 253),
  cut_off date NOT NULL CHECK (cut_off >= DATE '2000-01-01'),
  research_mode text NOT NULL CHECK (research_mode IN ('manual', 'mock', 'hosted', 'local')),
  evidence_kept integer NOT NULL CHECK (evidence_kept >= 1),
  evidence_dropped jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(evidence_dropped) = 'object'),
  claims jsonb NOT NULL CHECK (jsonb_typeof(claims) = 'array' AND jsonb_array_length(claims) BETWEEN 1 AND 12),
  plan jsonb NOT NULL CHECK (jsonb_typeof(plan) = 'array' AND jsonb_array_length(plan) BETWEEN 1 AND 7),
  week jsonb NOT NULL CHECK (jsonb_typeof(week) = 'array' AND jsonb_array_length(week) BETWEEN 1 AND 7),
  untrusted_data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(untrusted_data) = 'object'
                                                           AND length(untrusted_data::text) <= 4000),
  label text NOT NULL CHECK (label LIKE 'SIMULATION.%'),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  PRIMARY KEY (tenant_id, id)
);
CREATE INDEX counterfactual_run_host ON counterfactual_run (tenant_id, subject_host, cut_off);
SELECT app_enable_tenant_rls('counterfactual_run');

CREATE TABLE counterfactual_evidence (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  run_id uuid NOT NULL,
  seq integer NOT NULL CHECK (seq >= 1),
  host text NOT NULL CHECK (length(host) <= 253),
  published_on date NOT NULL,
  fetched_at timestamptz NOT NULL,
  text_sha256 text NOT NULL CHECK (text_sha256 ~ '^[0-9a-f]{64}$'),
  untrusted_data jsonb NOT NULL CHECK (jsonb_typeof(untrusted_data) = 'object'
                                       AND length(untrusted_data::text) <= 20000),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, run_id, seq),
  FOREIGN KEY (tenant_id, run_id) REFERENCES counterfactual_run (tenant_id, id)
);
SELECT app_enable_tenant_rls('counterfactual_evidence');

CREATE TABLE counterfactual_link (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  run_id uuid NOT NULL,
  link_hash text NOT NULL CHECK (link_hash ~ '^[0-9a-f]{64}$'),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  issued_by uuid NOT NULL,
  expires_at timestamptz NOT NULL,
  revoked_at timestamptz,
  revoked_by uuid,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, link_hash),
  FOREIGN KEY (tenant_id, run_id) REFERENCES counterfactual_run (tenant_id, id),
  FOREIGN KEY (tenant_id, issued_by) REFERENCES app_user (tenant_id, id),
  FOREIGN KEY (tenant_id, revoked_by) REFERENCES app_user (tenant_id, id),
  CHECK (expires_at > created_at AND expires_at <= created_at + interval '14 days'),
  CHECK ((revoked_at IS NULL) = (revoked_by IS NULL))
);
SELECT app_enable_tenant_rls('counterfactual_link');

-- Runs and evidence never change: refused for everyone, grants removed for the app role.
CREATE TRIGGER counterfactual_run_append_only BEFORE UPDATE OR DELETE ON counterfactual_run
  FOR EACH ROW EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER counterfactual_run_no_truncate BEFORE TRUNCATE ON counterfactual_run
  FOR EACH STATEMENT EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER counterfactual_evidence_append_only BEFORE UPDATE OR DELETE ON counterfactual_evidence
  FOR EACH ROW EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER counterfactual_evidence_no_truncate BEFORE TRUNCATE ON counterfactual_evidence
  FOR EACH STATEMENT EXECUTE FUNCTION forecast_append_only();
REVOKE UPDATE, DELETE, TRUNCATE ON counterfactual_run, counterfactual_evidence FROM cortex_app;

-- A link may only be revoked, once. Nothing else about it changes, and it is never deleted.
CREATE FUNCTION counterfactual_link_guard() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF TG_OP = 'UPDATE'
     AND OLD.revoked_at IS NULL
     AND NEW.revoked_at IS NOT NULL
     AND (to_jsonb(NEW) - 'revoked_at' - 'revoked_by') = (to_jsonb(OLD) - 'revoked_at' - 'revoked_by') THEN
    RETURN NEW;
  END IF;
  RAISE EXCEPTION 'counterfactual_link allows one revocation and nothing else: % refused', TG_OP
    USING ERRCODE = 'insufficient_privilege';
END
$$;
REVOKE ALL ON FUNCTION counterfactual_link_guard() FROM PUBLIC;
CREATE TRIGGER counterfactual_link_guard BEFORE UPDATE OR DELETE ON counterfactual_link
  FOR EACH ROW EXECUTE FUNCTION counterfactual_link_guard();
CREATE TRIGGER counterfactual_link_no_truncate BEFORE TRUNCATE ON counterfactual_link
  FOR EACH STATEMENT EXECUTE FUNCTION forecast_append_only();
REVOKE UPDATE, DELETE, TRUNCATE ON counterfactual_link FROM cortex_app;
GRANT UPDATE (revoked_at, revoked_by) ON counterfactual_link TO cortex_app;
