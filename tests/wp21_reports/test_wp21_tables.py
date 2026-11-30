"""The export's table list is explicit and complete. A new tenant table must be exported or
excluded with a reason; tables from packages built in parallel (migrations 0042 and up, other than
this one) are tolerated and reported as pending for the integration task."""
from __future__ import annotations

import gc
import os
import re
import warnings
from pathlib import Path

import pytest

from thallo.contracts.models import TenantRow
from thallo.reports import tables as tb

REFS = re.compile(r"REFERENCES (\w+)")


def test_every_tenant_table_is_exported_or_excluded_with_a_reason():
    failures, pending = tb.undeclared()
    assert not failures, (f"tenant tables neither exported nor excluded: {failures}. Add each to "
                          "thallo/reports/tables.py EXPORTED, or to EXCLUDED with a reason.")
    if pending:
        warnings.warn(f"tables from parallel packages awaiting an export entry: {pending}", stacklevel=1)


def test_completeness_holds_against_the_live_migrated_database(pg_urls):
    import psycopg

    with psycopg.connect(pg_urls["admin"]) as conn:
        failures, _ = tb.undeclared(conn)
    assert not failures, f"live database tenant tables not declared: {failures}"


def test_a_new_migration_table_fails_the_check(tmp_path):
    (tmp_path / "0041_new.sql").write_text("CREATE TABLE brand_new (\n  id uuid,\n  tenant_id uuid\n);\n")
    failures, pending = tb.undeclared(migrations=tmp_path)
    assert "brand_new" in failures and "brand_new" not in pending


def test_a_parallel_packages_table_is_tolerated_not_failed(tmp_path):
    (tmp_path / "0043_other.sql").write_text("CREATE TABLE other_pkg (\n  id uuid,\n  tenant_id uuid\n);\n")
    failures, pending = tb.undeclared(migrations=tmp_path)
    assert "other_pkg" in pending and "other_pkg" not in failures


def test_a_row_model_with_no_declaration_fails_the_check():
    class Ghost(TenantRow):
        __table__ = "ghost_wp21_table"

    failures, _ = tb.undeclared()
    assert "ghost_wp21_table" in failures
    del Ghost
    gc.collect()
    assert "ghost_wp21_table" not in tb.undeclared()[0]


def test_lists_are_disjoint_unique_and_reasoned():
    assert len(set(tb.EXPORTED)) == len(tb.EXPORTED)
    assert not set(tb.EXPORTED) & set(tb.EXCLUDED)
    assert all(isinstance(r, str) and len(r) > 15 for r in tb.EXCLUDED.values())
    assert set(tb.ARCHIVE_ONLY) <= set(tb.EXPORTED)


def test_secrets_sessions_and_keys_are_never_exported():
    assert not [t for t in tb.EXPORTED if tb.SECRET_WORDS.search(t)]
    for name in ("vault_secret", "api_token", "token_warning", "session", "signing_key", "connection"):
        assert name in tb.EXCLUDED


def test_every_exported_table_has_a_row_model():
    models = tb.load_models()
    assert [t for t in tb.EXPORTED if t not in models] == []


def test_exported_order_puts_parents_before_children():
    deps: dict[str, set[str]] = {}
    for f in sorted(tb.MIGRATIONS.glob("[0-9]*.sql")):
        for m in tb._CREATE.finditer(f.read_text()):
            deps.setdefault(m.group(1), set()).update(REFS.findall(m.group(2)))
    pos = {t: i for i, t in enumerate(tb.EXPORTED)}
    bad = [(t, d) for t in tb.EXPORTED for d in deps.get(t, ()) if d in pos and d != t and pos[d] > pos[t]]
    assert bad == [], f"children listed before their parents: {bad}"


def test_migration_0045_is_the_only_new_migration_of_this_package():
    mine = sorted(p.name for p in tb.MIGRATIONS.glob("0045_*.sql"))
    assert mine == ["0045_wp21_reports.sql"]
    text = (tb.MIGRATIONS / mine[0]).read_text()
    assert "app_enable_tenant_rls('report_receipt')" in text
    assert "SUPERUSER" not in text and "BYPASSRLS" not in text and "\u2014" not in text
    assert Path(os.fspath(tb.MIGRATIONS)).is_dir()


def test_the_formerly_excluded_tables_are_exported_not_excluded():
    for t in ("claim_pack_import", "gbp_decision", "gbp_inbox_item", "gbp_profile_proposal", "gbp_reply_draft",
              "page_brief", "signal_pull"):
        assert t in tb.EXPORTED and t not in tb.EXCLUDED
    assert "gbp_decision" in tb.ARCHIVE_ONLY


def test_load_models_tolerates_only_a_missing_optional_package(monkeypatch):
    real = tb.importlib.import_module

    def optional_missing(name, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        if name == "thallo.signals":
            raise ModuleNotFoundError("No module named 'somevendor'", name="somevendor")
        return real(name, *a, **k)

    monkeypatch.setattr(tb.importlib, "import_module", optional_missing)
    assert "claim" in tb.load_models()  # a missing vendor package alone does not stop discovery


@pytest.mark.parametrize("exc", [ImportError("cannot import name x"), SyntaxError("bad"), RuntimeError("boom"),
                                 ModuleNotFoundError("No module named 'thallo.gone'", name="thallo.gone")])
def test_load_models_fails_closed_on_any_other_error_and_so_does_export(monkeypatch, exc, tmp_path):
    real = tb.importlib.import_module

    def broken(name, *a, **k):  # noqa: ANN001, ANN002, ANN003, ANN202
        if name == "thallo.signals":
            raise exc
        return real(name, *a, **k)

    monkeypatch.setattr(tb.importlib, "import_module", broken)
    with pytest.raises(type(exc)):
        tb.load_models()
    from thallo.reports import export as ex
    with pytest.raises(type(exc)):  # export never goes ahead on a partial model set
        ex.export_client(object(), None, tmp_path / "out", __import__("datetime").datetime.now())
