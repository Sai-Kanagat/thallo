-- WP-42 quote snapshots. No payment credentials or provider-side actions are stored here.
CREATE TABLE sales_quote (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  customer_label text NOT NULL CHECK (length(customer_label) BETWEEN 1 AND 160),
  currency text NOT NULL CHECK (currency ~ '^[A-Z]{3}$'),
  items jsonb NOT NULL CHECK (jsonb_typeof(items) = 'array' AND jsonb_array_length(items) BETWEEN 1 AND 50),
  total numeric(16,4) NOT NULL CHECK (total > 0),
  state text NOT NULL CHECK (state IN ('draft', 'approved')),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  approved_by uuid,
  approved_at timestamptz,
  payment_reference text CHECK (payment_reference IS NULL OR length(payment_reference) BETWEEN 1 AND 200),
  payment_reference_by uuid,
  payment_reference_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id),
  FOREIGN KEY (tenant_id, payment_reference_by) REFERENCES app_user (tenant_id, id),
  CHECK ((state = 'draft' AND approved_by IS NULL AND approved_at IS NULL) OR
         (state = 'approved' AND approved_by IS NOT NULL AND approved_at IS NOT NULL)),
  CHECK ((payment_reference IS NULL AND payment_reference_by IS NULL AND payment_reference_at IS NULL) OR
         (payment_reference IS NOT NULL AND payment_reference_by IS NOT NULL AND payment_reference_at IS NOT NULL))
);
CREATE INDEX sales_quote_recent ON sales_quote (tenant_id, created_at DESC);
SELECT app_enable_tenant_rls('sales_quote');

-- Protect the approved snapshot and the first manually entered payment reference. PostgreSQL
-- serializes concurrent row updates, so the second writer sees these values and cannot replace them.
CREATE FUNCTION sales_quote_guard() RETURNS trigger
LANGUAGE plpgsql
SET search_path = pg_catalog
AS $$
BEGIN
  IF OLD.state = 'approved' AND (
       NEW.customer_label IS DISTINCT FROM OLD.customer_label OR
       NEW.currency IS DISTINCT FROM OLD.currency OR
       NEW.items IS DISTINCT FROM OLD.items OR
       NEW.total IS DISTINCT FROM OLD.total OR
       NEW.content_sha256 IS DISTINCT FROM OLD.content_sha256 OR
       NEW.state IS DISTINCT FROM OLD.state OR
       NEW.approved_by IS DISTINCT FROM OLD.approved_by OR
       NEW.approved_at IS DISTINCT FROM OLD.approved_at
  ) THEN
    RAISE EXCEPTION 'approved quote snapshot is immutable' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.payment_reference IS NOT NULL AND (
       NEW.payment_reference IS DISTINCT FROM OLD.payment_reference OR
       NEW.payment_reference_by IS DISTINCT FROM OLD.payment_reference_by OR
       NEW.payment_reference_at IS DISTINCT FROM OLD.payment_reference_at
  ) THEN
    RAISE EXCEPTION 'payment reference is immutable' USING ERRCODE = 'check_violation';
  END IF;
  IF OLD.payment_reference IS NULL AND NEW.payment_reference IS NOT NULL AND OLD.state <> 'approved' THEN
    RAISE EXCEPTION 'payment reference requires an approved quote' USING ERRCODE = 'check_violation';
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION sales_quote_guard() FROM PUBLIC;
CREATE TRIGGER sales_quote_guard BEFORE UPDATE ON sales_quote
  FOR EACH ROW EXECUTE FUNCTION sales_quote_guard();
