-- WP-45: explicit human opt-in for the earned reply beta, independently per tenant and channel.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.

CREATE TABLE earned_reply_opt_in (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  channel text NOT NULL CHECK (channel ~ '^[a-z_]{1,40}$'),
  enabled boolean NOT NULL DEFAULT false,
  configured_by uuid,
  configured_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, channel),
  FOREIGN KEY (tenant_id, configured_by) REFERENCES app_user (tenant_id, id),
  CHECK (NOT enabled OR (configured_by IS NOT NULL AND configured_at IS NOT NULL))
);
SELECT app_enable_tenant_rls('earned_reply_opt_in');
REVOKE DELETE, TRUNCATE ON earned_reply_opt_in FROM cortex_app;
