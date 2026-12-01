-- 0049_wp32_panel.sql (WP-32): the buyer panel. Sealed rankings, scored once, append-only.
-- No BEGIN or COMMIT: scripts/migrate.py wraps this file in one transaction.
--
-- A round holds the panel's ranking and the naive baseline (the options in the order given), hashed
-- together and chained per tenant. Whatever the panel wrote about an option is outside text and sits
-- only in untrusted_data. There is no vote column: the vote is worked out from panel_score.
-- Reuses forecast_append_only() from 0033. No role attributes are named.

CREATE TABLE panel_round (
  id uuid PRIMARY KEY,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  brief_id uuid NOT NULL,
  seq integer NOT NULL CHECK (seq >= 1),
  metric text NOT NULL CHECK (metric ~ '^[a-z][a-z0-9_]{0,63}$'),
  day integer NOT NULL CHECK (day IN (2, 7, 14)),
  option_ids jsonb NOT NULL CHECK (jsonb_typeof(option_ids) = 'array' AND jsonb_array_length(option_ids) BETWEEN 2 AND 12),
  panel_ranking jsonb NOT NULL CHECK (jsonb_typeof(panel_ranking) = 'array'
                                      AND jsonb_array_length(panel_ranking) = jsonb_array_length(option_ids)),
  mode text NOT NULL CHECK (mode IN ('manual', 'text')),
  untrusted_data jsonb NOT NULL DEFAULT '{}'::jsonb CHECK (jsonb_typeof(untrusted_data) = 'object'
                                                           AND length(untrusted_data::text) <= 6000),
  sealed_at timestamptz NOT NULL,
  prev_hash text CHECK (prev_hash IS NULL OR prev_hash ~ '^[0-9a-f]{64}$'),
  seal_hash text NOT NULL CHECK (seal_hash ~ '^[0-9a-f]{64}$'),
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, seq),
  UNIQUE (tenant_id, brief_id, metric),
  FOREIGN KEY (tenant_id, brief_id) REFERENCES brief (tenant_id, id)
);
SELECT app_enable_tenant_rls('panel_round');

CREATE TABLE panel_score (
  id uuid PRIMARY KEY,
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL REFERENCES tenant(id),
  round_id uuid NOT NULL,
  actuals jsonb NOT NULL CHECK (jsonb_typeof(actuals) = 'object'),
  ranked integer NOT NULL CHECK (ranked >= 0 AND ranked <= 12),
  panel_error double precision CHECK (panel_error IS NULL OR (panel_error >= 0 AND panel_error <= 2)),
  baseline_error double precision CHECK (baseline_error IS NULL OR (baseline_error >= 0 AND baseline_error <= 2)),
  beat_baseline boolean,
  scored_at timestamptz NOT NULL,
  UNIQUE (tenant_id, id),
  UNIQUE (tenant_id, round_id),
  CHECK ((panel_error IS NULL) = (baseline_error IS NULL) AND (panel_error IS NULL) = (beat_baseline IS NULL)),
  FOREIGN KEY (tenant_id, round_id) REFERENCES panel_round (tenant_id, id)
);
SELECT app_enable_tenant_rls('panel_score');

-- Sealed rounds and their scores never change: refused for everyone, grants removed for the app role.
CREATE TRIGGER panel_round_append_only BEFORE UPDATE OR DELETE ON panel_round
  FOR EACH ROW EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER panel_round_no_truncate BEFORE TRUNCATE ON panel_round
  FOR EACH STATEMENT EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER panel_score_append_only BEFORE UPDATE OR DELETE ON panel_score
  FOR EACH ROW EXECUTE FUNCTION forecast_append_only();
CREATE TRIGGER panel_score_no_truncate BEFORE TRUNCATE ON panel_score
  FOR EACH STATEMENT EXECUTE FUNCTION forecast_append_only();
REVOKE UPDATE, DELETE, TRUNCATE ON panel_round, panel_score FROM cortex_app;

-- The chain head, one row per tenant, written only by the trigger below (owner rights). The app role
-- may read it and nothing else, so dropping the newest rounds cannot go unnoticed.
CREATE TABLE panel_head (
  id uuid PRIMARY KEY,            -- the tenant id: one head per tenant
  created_at timestamptz NOT NULL,
  tenant_id uuid NOT NULL UNIQUE REFERENCES tenant(id),
  seq integer NOT NULL CHECK (seq >= 1),
  seal_hash text NOT NULL CHECK (seal_hash ~ '^[0-9a-f]{64}$'),
  updated_at timestamptz NOT NULL,
  CHECK (id = tenant_id)
);
SELECT app_enable_tenant_rls('panel_head');
REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON panel_head FROM cortex_app;

-- Every new round must extend the chain: seq one past the head, prev_hash the head's hash.
CREATE FUNCTION panel_extend_head() RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = pg_catalog
AS $$
DECLARE
  h public.panel_head%ROWTYPE;
BEGIN
  SELECT * INTO h FROM public.panel_head WHERE id = NEW.tenant_id FOR UPDATE;
  IF NOT FOUND THEN
    IF NEW.seq <> 1 OR NEW.prev_hash IS NOT NULL THEN
      RAISE EXCEPTION 'panel chain: the first round must be seq 1 with no prev_hash'
        USING ERRCODE = 'check_violation';
    END IF;
    INSERT INTO public.panel_head (id, created_at, tenant_id, seq, seal_hash, updated_at)
      VALUES (NEW.tenant_id, NEW.created_at, NEW.tenant_id, NEW.seq, NEW.seal_hash, NEW.created_at);
  ELSE
    IF NEW.seq <> h.seq + 1 OR NEW.prev_hash IS DISTINCT FROM h.seal_hash THEN
      RAISE EXCEPTION 'panel chain: seq % does not extend the head %', NEW.seq, h.seq
        USING ERRCODE = 'check_violation';
    END IF;
    UPDATE public.panel_head SET seq = NEW.seq, seal_hash = NEW.seal_hash, updated_at = NEW.created_at
      WHERE id = NEW.tenant_id;
  END IF;
  RETURN NEW;
END
$$;
REVOKE ALL ON FUNCTION panel_extend_head() FROM PUBLIC;
CREATE TRIGGER panel_extend_head BEFORE INSERT ON panel_round
  FOR EACH ROW EXECUTE FUNCTION panel_extend_head();
