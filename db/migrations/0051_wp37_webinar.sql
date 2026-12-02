CREATE TABLE webinar_session (
  id uuid NOT NULL,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  play_id uuid NOT NULL,
  month date NOT NULL CHECK (EXTRACT(DAY FROM month) = 1),
  host text NOT NULL CHECK (length(btrim(host)) > 0),
  topic text NOT NULL CHECK (length(btrim(topic)) > 0),
  starts_at timestamptz NOT NULL CHECK (starts_at > created_at),
  ends_at timestamptz NOT NULL CHECK (ends_at > starts_at),
  PRIMARY KEY (tenant_id, id),
  UNIQUE (tenant_id, month),
  FOREIGN KEY (tenant_id, play_id) REFERENCES play (tenant_id, id)
);
SELECT app_enable_tenant_rls('webinar_session');
REVOKE UPDATE, DELETE, TRUNCATE ON webinar_session FROM cortex_app;
