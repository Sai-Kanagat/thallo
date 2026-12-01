"""Migration 0050 and the classification of its tables. Static: no database needed. The Postgres half
(applying the migration, RLS, the triggers) runs in scripts/ci.sh where DATABASE_URL is set."""
from __future__ import annotations

import re

from thallo.reports import authority as au
from thallo.reports import tables as tb

SQL = (tb.MIGRATIONS / "0050_wp31_counterfactual.sql").read_text()
MINE = ("counterfactual_run", "counterfactual_evidence", "counterfactual_link")


def test_every_table_has_rls_and_is_protected_from_change():
    for t in MINE:
        assert f"app_enable_tenant_rls('{t}')" in SQL
    assert re.search(r"REVOKE UPDATE, DELETE, TRUNCATE ON counterfactual_run, counterfactual_evidence FROM cortex_app",
                     SQL)
    assert "REVOKE UPDATE, DELETE, TRUNCATE ON counterfactual_link FROM cortex_app" in SQL
    assert "GRANT UPDATE (revoked_at, revoked_by) ON counterfactual_link TO cortex_app" in SQL
    for trig in ("counterfactual_run_append_only", "counterfactual_run_no_truncate",
                 "counterfactual_evidence_append_only", "counterfactual_evidence_no_truncate",
                 "counterfactual_link_guard", "counterfactual_link_no_truncate"):
        assert f"CREATE TRIGGER {trig}" in SQL
    assert "interval '14 days'" in SQL and "SUPERUSER" not in SQL and "BYPASSRLS" not in SQL
    assert chr(0x2014) not in SQL and chr(0x2013) not in SQL


def test_tables_are_classified_and_found_by_the_completeness_check():
    created = tb.migration_tenant_tables()
    assert {t for t in MINE if created.get(t) == 50} == set(MINE)  # 0050 is tolerated by the generic check, so assert
    for t in MINE:
        assert t in tb.EXPORTED + tuple(tb.EXCLUDED)
        assert (t in au.NO_STATE) == (t in tb.EXPORTED)  # NO_STATE covers exported tables only
    assert "counterfactual_link" in tb.EXCLUDED and "counterfactual_link" not in tb.EXPORTED
    assert "counterfactual_run" in tb.EXPORTED and "counterfactual_evidence" in tb.EXPORTED
    assert tb.EXPORTED.index("counterfactual_run") < tb.EXPORTED.index("counterfactual_evidence")
    failures, _pending = tb.undeclared()
    assert not [t for t in failures if t in MINE]
    models = tb.load_models()
    assert all(t in models for t in MINE)


def test_no_row_model_has_a_column_that_could_authorise_anything():
    for t in MINE:
        assert au.state_like_columns(tb.load_models()[t]) == []


def test_the_link_row_never_holds_the_link_itself():
    cols = set(tb.load_models()["counterfactual_link"].model_fields)
    assert "link_hash" in cols and not cols & {"token", "link", "url", "secret"}
