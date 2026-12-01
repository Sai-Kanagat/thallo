-- 0047_wp35_billing.sql (WP-35): the outcome pricing ledger. Every row is append-only.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
-- A statement line links to the one approval, publication or booking that earned it; a line with
-- no link, or with two, is refused by a CHECK. Amounts are integer cents in the client's currency.

CREATE TABLE billing_rate (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  kind text NOT NULL CHECK (kind IN ('approval', 'publication', 'booking')),
  amount_cents bigint NOT NULL CHECK (amount_cents BETWEEN 1 AND 100000000),
  set_by uuid NOT NULL,
  set_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, set_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('billing_rate');

CREATE TABLE billing_statement (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  period text NOT NULL CHECK (period ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'),
  currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  total_cents bigint NOT NULL CHECK (total_cents BETWEEN 1 AND 100000000),
  line_count integer NOT NULL CHECK (line_count BETWEEN 1 AND 5000),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  issued_by uuid NOT NULL,
  issued_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, period),
  FOREIGN KEY (tenant_id, issued_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('billing_statement');

CREATE TABLE billing_line (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  statement_id uuid NOT NULL,
  kind text NOT NULL CHECK (kind IN ('approval', 'publication', 'booking')),
  approval_id uuid,
  publication_id uuid,
  booking_id uuid,
  amount_cents bigint NOT NULL CHECK (amount_cents BETWEEN 1 AND 100000000),
  earned_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, statement_id) REFERENCES billing_statement (tenant_id, id),
  FOREIGN KEY (tenant_id, approval_id) REFERENCES approval (tenant_id, id),
  FOREIGN KEY (tenant_id, publication_id) REFERENCES publication (tenant_id, id),
  FOREIGN KEY (tenant_id, booking_id) REFERENCES booking (tenant_id, id),
  UNIQUE (tenant_id, approval_id),
  UNIQUE (tenant_id, publication_id),
  UNIQUE (tenant_id, booking_id),
  CHECK (num_nonnulls(approval_id, publication_id, booking_id) = 1),
  CHECK ((kind = 'approval') = (approval_id IS NOT NULL)),
  CHECK ((kind = 'publication') = (publication_id IS NOT NULL)),
  CHECK ((kind = 'booking') = (booking_id IS NOT NULL))
);
CREATE INDEX billing_line_statement ON billing_line (tenant_id, statement_id);
SELECT app_enable_tenant_rls('billing_line');

-- Append-only for the app role, and for anyone else too: the trigger refuses every UPDATE, DELETE
-- and TRUNCATE. Changing that takes a migration run by the owner.
REVOKE UPDATE, DELETE, TRUNCATE ON billing_rate, billing_statement, billing_line FROM cortex_app;

CREATE FUNCTION billing_append_only() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  RAISE EXCEPTION '% is append-only: % refused', TG_TABLE_NAME, TG_OP
    USING ERRCODE = 'insufficient_privilege';
END
$$;
REVOKE ALL ON FUNCTION billing_append_only() FROM PUBLIC;

CREATE TRIGGER billing_rate_append_only BEFORE UPDATE OR DELETE ON billing_rate
  FOR EACH ROW EXECUTE FUNCTION billing_append_only();
CREATE TRIGGER billing_rate_no_truncate BEFORE TRUNCATE ON billing_rate
  FOR EACH STATEMENT EXECUTE FUNCTION billing_append_only();
CREATE TRIGGER billing_statement_append_only BEFORE UPDATE OR DELETE ON billing_statement
  FOR EACH ROW EXECUTE FUNCTION billing_append_only();
CREATE TRIGGER billing_statement_no_truncate BEFORE TRUNCATE ON billing_statement
  FOR EACH STATEMENT EXECUTE FUNCTION billing_append_only();
CREATE TRIGGER billing_line_append_only BEFORE UPDATE OR DELETE ON billing_line
  FOR EACH ROW EXECUTE FUNCTION billing_append_only();
CREATE TRIGGER billing_line_no_truncate BEFORE TRUNCATE ON billing_line
  FOR EACH STATEMENT EXECUTE FUNCTION billing_append_only();
