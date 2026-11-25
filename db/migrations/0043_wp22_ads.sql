-- 0043_wp22_ads.sql (WP-22): the ads desk. No BEGIN or COMMIT: scripts/migrate.py wraps this file.
--
-- ad_consent         one person's own yes to their hashed contact details going to ad platforms.
--                    Separate from consent to be messaged: neither implies the other.
-- ad_spend_import    one accepted CSV or platform pull: who, when, how many rows, hash of the bytes.
-- ad_change          the change checklist. One open change per campaign at a time. Nothing here
--                    authorises spend: a budget change also needs its signed proposal.
-- ad_outcome_upload  which outcome went to which platform, once. Holds no contact data, hashed or not.
-- spend_snapshot     one campaign-level row per day (its unique does not cover a null ad_id).

CREATE UNIQUE INDEX spend_snapshot_campaign_day ON spend_snapshot (tenant_id, campaign_id, day) WHERE ad_id IS NULL;

CREATE TABLE ad_consent (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  person_id uuid NOT NULL,
  evidence text NOT NULL CHECK (length(evidence) BETWEEN 1 AND 300),
  given_at timestamptz NOT NULL,
  recorded_by uuid NOT NULL,
  withdrawn_at timestamptz,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, person_id) REFERENCES person (tenant_id, id),
  FOREIGN KEY (tenant_id, recorded_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('ad_consent');

CREATE TABLE ad_spend_import (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  platform text NOT NULL,
  source text NOT NULL CHECK (source IN ('csv', 'pull')),
  content_sha256 text NOT NULL CHECK (content_sha256 ~ '^[0-9a-f]{64}$'),
  row_count integer NOT NULL CHECK (row_count BETWEEN 0 AND 5000),
  added integer NOT NULL,
  corrected integer NOT NULL,
  imported_by uuid NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, imported_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('ad_spend_import');

CREATE TABLE ad_change (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  campaign_id uuid NOT NULL,
  ad_id uuid,
  spend_proposal_id uuid,
  kind text NOT NULL CHECK (kind IN ('create_paused', 'create_ad', 'pause', 'apply_signed')),
  status text NOT NULL CHECK (status IN ('open', 'done', 'failed', 'cancelled')),
  steps jsonb NOT NULL DEFAULT '[]'::jsonb,
  reason text NOT NULL CHECK (length(reason) BETWEEN 1 AND 300),
  attempt integer NOT NULL DEFAULT 1 CHECK (attempt BETWEEN 1 AND 3),
  provider text,
  provider_note text,
  closed_by uuid,
  closed_at timestamptz,
  live_daily numeric(14,4),
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaign (tenant_id, id),
  FOREIGN KEY (tenant_id, ad_id) REFERENCES ad (tenant_id, id),
  FOREIGN KEY (tenant_id, spend_proposal_id) REFERENCES spend_proposal (tenant_id, id),
  FOREIGN KEY (tenant_id, closed_by) REFERENCES app_user (tenant_id, id),
  CHECK ((kind = 'apply_signed') <= (spend_proposal_id IS NOT NULL))
);
CREATE UNIQUE INDEX ad_change_one_open ON ad_change (tenant_id, campaign_id) WHERE status = 'open';
SELECT app_enable_tenant_rls('ad_change');

CREATE TABLE ad_outcome_upload (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  platform text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('qualified', 'booked', 'won')),
  subject_id uuid NOT NULL,
  ad_consent_id uuid NOT NULL,
  status text NOT NULL CHECK (status IN ('claimed', 'manual', 'sent', 'failed')),
  uploaded_by uuid NOT NULL,
  provider text,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, platform, kind, subject_id),
  FOREIGN KEY (tenant_id, ad_consent_id) REFERENCES ad_consent (tenant_id, id),
  FOREIGN KEY (tenant_id, uploaded_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('ad_outcome_upload');
