-- 0046_wp39_concierge.sql (WP-39): the disclosed concierge. Off unless a row says enabled.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
-- No conversation is stored. A handover row exists only with the visitor's consent, and its
-- contact and message are erased when a person closes it or after the retention time.

CREATE TABLE concierge_setting (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  enabled boolean NOT NULL DEFAULT false,
  booking_url text CHECK (booking_url IS NULL OR (length(booking_url) <= 300 AND booking_url ~ '^https://')),
  enabled_by uuid,
  enabled_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id),
  FOREIGN KEY (tenant_id, enabled_by) REFERENCES app_user (tenant_id, id),
  CHECK (NOT enabled OR (booking_url IS NOT NULL AND enabled_by IS NOT NULL AND enabled_at IS NOT NULL))
);
SELECT app_enable_tenant_rls('concierge_setting');

CREATE TABLE concierge_topic (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  claim_id uuid NOT NULL,
  phrases jsonb NOT NULL,
  active boolean NOT NULL DEFAULT false,
  approved_by uuid NOT NULL,
  approved_at timestamptz NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, claim_id) REFERENCES claim (tenant_id, id),
  FOREIGN KEY (tenant_id, approved_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('concierge_topic');

CREATE TABLE concierge_handover (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  reason text NOT NULL CHECK (reason ~ '^[a-z_]{1,40}$'),
  language text NOT NULL CHECK (language IN ('en', 'it', 'ta')),
  state text NOT NULL DEFAULT 'open' CHECK (state IN ('open', 'closed', 'erased')),
  contact text CHECK (contact IS NULL OR length(contact) <= 120),
  untrusted_message text CHECK (untrusted_message IS NULL OR length(untrusted_message) <= 500),
  consent_version text NOT NULL CHECK (length(consent_version) BETWEEN 1 AND 40),
  consent_at timestamptz NOT NULL,
  closed_by uuid,
  closed_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, closed_by) REFERENCES app_user (tenant_id, id),
  CHECK ((state = 'open') = (contact IS NOT NULL)),
  CHECK (state = 'open' OR untrusted_message IS NULL),
  CHECK ((state = 'closed') = (closed_by IS NOT NULL AND closed_at IS NOT NULL))
);
CREATE INDEX concierge_handover_open ON concierge_handover (tenant_id, consent_at, id) WHERE state = 'open';
SELECT app_enable_tenant_rls('concierge_handover');

REVOKE DELETE, TRUNCATE ON concierge_setting, concierge_topic, concierge_handover FROM cortex_app;
