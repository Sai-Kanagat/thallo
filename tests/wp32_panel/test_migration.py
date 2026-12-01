"""Migration 0049 and the classification of its tables. Static: no database needed. The Postgres half
(applying the migration, RLS, the head trigger) runs in scripts/ci.sh where DATABASE_URL is set."""
from __future__ import annotations

import re

from thallo.reports import authority as au
from thallo.reports import tables as tb

SQL = (tb.MIGRATIONS / "0049_wp32_panel.sql").read_text()
MINE = ("panel_round", "panel_score", "panel_head")


def test_every_table_has_rls_and_the_sealed_ones_are_append_only():
    for t in MINE:
        assert f"app_enable_tenant_rls('{t}')" in SQL
    assert re.search(r"REVOKE UPDATE, DELETE, TRUNCATE ON panel_round, panel_score FROM cortex_app", SQL)
    assert re.search(r"REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON panel_head FROM cortex_app", SQL)
    for trig in ("panel_round_append_only", "panel_round_no_truncate", "panel_score_append_only",
                 "panel_score_no_truncate", "panel_extend_head"):
        assert f"CREATE TRIGGER {trig}" in SQL
    assert "SUPERUSER" not in SQL and "BYPASSRLS" not in SQL and chr(0x2014) not in SQL


def test_tables_are_classified_and_found_by_the_completeness_check():
    created = tb.migration_tenant_tables()
    assert {t for t in MINE if created.get(t) == 49} == set(MINE)
    for t in MINE:
        assert t in tb.EXPORTED and t not in tb.EXCLUDED and t in au.NO_STATE
    failures, _pending = tb.undeclared()
    assert not [t for t in failures if t in MINE]
    models = tb.load_models()
    assert all(t in models for t in MINE)


def test_no_row_model_has_a_column_that_could_authorise_anything():
    for t in MINE:
        assert au.state_like_columns(tb.load_models()[t]) == []
