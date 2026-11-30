-- 0048_wp34_holdout.sql (WP-34): holdout experiments. A record of which regions or weeks withheld ads.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
-- Both tables are insert-only. The arm of each unit is fixed when the experiment is created, so it cannot
-- be changed after the numbers are seen.

CREATE TABLE holdout_experiment (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  campaign_id uuid NOT NULL,
  mode text NOT NULL CHECK (mode IN ('region', 'week')),
  start_day date NOT NULL,
  end_day date NOT NULL,
  spend_floor numeric(12, 2) NOT NULL CHECK (spend_floor >= 0),
  min_units integer NOT NULL CHECK (min_units >= 3),
  seed bigint NOT NULL CHECK (seed >= 0),
  assignment jsonb NOT NULL,
  created_by uuid NOT NULL,
  PRIMARY KEY (tenant_id, id),
  FOREIGN KEY (tenant_id, campaign_id) REFERENCES campaign (tenant_id, id),
  FOREIGN KEY (tenant_id, created_by) REFERENCES app_user (tenant_id, id),
  CHECK (end_day >= start_day)
);
CREATE INDEX holdout_experiment_campaign ON holdout_experiment (tenant_id, campaign_id, start_day);
SELECT app_enable_tenant_rls('holdout_experiment');

CREATE TABLE holdout_observation (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  experiment_id uuid NOT NULL,
  unit_key text NOT NULL CHECK (length(unit_key) BETWEEN 1 AND 40),
  spend numeric(12, 2) NOT NULL CHECK (spend >= 0),
  outcomes numeric(12, 2) NOT NULL CHECK (outcomes >= 0),
  recorded_by uuid NOT NULL,
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, experiment_id, unit_key),
  FOREIGN KEY (tenant_id, experiment_id) REFERENCES holdout_experiment (tenant_id, id),
  FOREIGN KEY (tenant_id, recorded_by) REFERENCES app_user (tenant_id, id)
);
SELECT app_enable_tenant_rls('holdout_observation');

REVOKE UPDATE, DELETE, TRUNCATE ON holdout_experiment, holdout_observation FROM cortex_app;
