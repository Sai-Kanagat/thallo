-- WP-38: One complete observation per tenant, tracker configuration and scheduled slot.
CREATE TABLE som_check (
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  tracker_key text NOT NULL CHECK (tracker_key ~ '^[0-9a-f]{64}$'),
  scheduled_at timestamptz NOT NULL,
  checked_at timestamptz NOT NULL CHECK (checked_at >= scheduled_at),
  source text NOT NULL,
  brand text NOT NULL,
  mentions jsonb NOT NULL CHECK (jsonb_typeof(mentions) = 'array'),
  PRIMARY KEY (tenant_id, tracker_key, scheduled_at)
);
SELECT app_enable_tenant_rls('som_check');
REVOKE UPDATE, DELETE, TRUNCATE ON som_check FROM cortex_app;
