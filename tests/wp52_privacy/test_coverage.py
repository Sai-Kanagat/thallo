"""Every tenant table is classified for erasure; the new tables are classified for export and authority."""
from __future__ import annotations

import re
from pathlib import Path

from thallo.connections.registry import ProviderRegistry
from thallo.contracts.models import Tenant, TenantRow
from thallo.extensions.privacy import PROCESSORS, connection_processors, coverage, processors_of
from thallo.extensions.privacy import processors as pr
from thallo.extensions.privacy.records import DataKind
from thallo.reports import authority, tables

MIGRATION = Path(__file__).resolve().parents[2] / "db" / "migrations" / "0056_wp52_privacy.sql"
MINE = {"erasure_request", "erasure_log", "retention_policy"}


def all_tenant_tables() -> set[str]:
    found = set(tables.migration_tenant_tables())
    return found | {t for t, c in tables.load_models().items() if issubclass(c, TenantRow) and c is not Tenant}


def test_every_tenant_table_is_in_exactly_one_erasure_list():
    lists = (set(coverage.RULES), set(coverage.GAPS), set(coverage.NOT_PERSONAL))
    assert not (lists[0] & lists[1] or lists[0] & lists[2] or lists[1] & lists[2])
    missing = all_tenant_tables() - coverage.classified()
    assert not missing, f"classify these in thallo/extensions/privacy/coverage.py: {sorted(missing)}"
    assert not coverage.classified() - all_tenant_tables()


def test_every_rule_names_a_real_table_and_every_reason_is_written():
    models = tables.load_models()
    for name, rule in coverage.RULES.items():
        assert models[name] is rule.model and rule.what
    assert all(len(r) > 15 for r in {**coverage.GAPS, **coverage.NOT_PERSONAL}.values())


def test_the_new_tables_are_classified_for_export_and_import_authority():
    assert MINE <= set(tables.EXPORTED) and MINE <= set(tables.ARCHIVE_ONLY)
    failures, pending = tables.undeclared()
    assert not (MINE & set(failures)) and not (MINE & set(pending))
    parents = {"erasure_request": "app_user", "erasure_log": "erasure_request", "retention_policy": "app_user"}
    order = {t: i for i, t in enumerate(tables.EXPORTED)}
    assert all(order[p] < order[c] for c, p in parents.items())  # a restore inserts parents first
    covered = set(authority.NO_STATE) | set(authority.RULES) | set(authority.KEPT)
    assert MINE <= covered
    models = tables.load_models()
    for t in MINE:  # a state-like column with no reason would fail the wp21 check; this names the three
        cols = authority.state_like_columns(models[t])
        assert set(cols) <= set(authority.KEPT.get(t, {}))


def test_migration_0056_enables_rls_on_and_locks_every_new_table():
    sql = MIGRATION.read_text()
    created = set(re.findall(r"CREATE TABLE (\w+)", sql))
    assert created == MINE
    for t in created:
        assert f"SELECT app_enable_tenant_rls('{t}')" in sql and f"{t}_append_only" in sql
    assert "REVOKE UPDATE, DELETE, TRUNCATE ON erasure_request, erasure_log, retention_policy FROM cortex_app" in sql
    assert {k.value for k in DataKind} == set(re.search(r"data_kind text CHECK \(data_kind IN \((.*?)\)\)", sql)
                                              .group(1).replace("'", "").replace(" ", "").split(","))


def test_the_processor_list_covers_exactly_the_registered_providers():
    registered = {(c.value, n) for (c, n) in ProviderRegistry.with_discovered()._entries}
    listed = set(PROCESSORS) | set(pr.NONE)
    assert registered - listed == set(), "add the provider to thallo/extensions/privacy/processors.py"
    assert listed - registered == set(), "stale entry"
    assert not set(PROCESSORS) & set(pr.NONE)
    assert all(p.party and p.endpoint and p.receives for ps in PROCESSORS.values() for p in ps)


def test_unknown_providers_are_shown_as_unlisted_never_as_safe():
    assert processors_of("messaging", "resend")[0].party == "Resend"
    assert processors_of("messaging", "manual") == () and processors_of("messaging", "nobody") is None

    class C:
        id, capability, provider, mode, enabled, priority = "x", type("E", (), {"value": "crm"}), "nobody", \
            type("E", (), {"value": "hosted"}), True, 0

    row = connection_processors([C()])[0]
    assert row["listed"] is False and row["processors"] == []


def test_mentions_matches_whole_identifiers_only():
    from thallo.extensions.privacy.coverage import mentions
    from thallo.extensions.privacy.records import SubjectKind as K

    assert mentions("write to Bo@X.it please", K.EMAIL, "bo@x.it")
    assert not mentions("write to jumbo@x.it", K.EMAIL, "bo@x.it")
    assert not mentions("bo@x.italia.com", K.EMAIL, "bo@x.it")
    assert mentions("call +39 333 123 4567", K.PHONE, "+393331234567")
    assert mentions("call 333-123-4567 after 6", K.PHONE, "+393331234567")
    assert not mentions("call +39 333 123 45678", K.PHONE, "+393331234567")
    assert not mentions("order 12 and 3331234567 9", K.PHONE, "+3933312345")
    assert not mentions("room 4567", K.PHONE, "+393331234567")


def test_mentions_finds_wrapped_and_adjacent_occurrences():
    from thallo.extensions.privacy.coverage import mentions
    from thallo.extensions.privacy.records import SubjectKind as K

    for text in ("mailto:bo@x.it", "<bo@x.it>", "`bo@x.it`", "[me](mailto:bo@x.it)", "?to=bo@x.it&x=1",
                 "(bo@x.it).", "BO@X.IT"):
        assert mentions(text, K.EMAIL, "bo@x.it"), text
    assert not mentions("bo@x.it.evil.com", K.EMAIL, "bo@x.it")
    assert mentions("ring 3331234567/0612345678", K.PHONE, "+393331234567")
    assert mentions("tel:0039 333 1234567", K.PHONE, "+393331234567")
    assert not mentions("+44 333 1234567", K.PHONE, "+393331234567")
    assert not mentions("13331234567", K.PHONE, "+393331234567")


def test_mentions_handles_separator_runs_prefixes_and_folding():
    from thallo.extensions.privacy.coverage import mentions
    from thallo.extensions.privacy.records import SubjectKind as K

    assert mentions("call 333 / 123 - 4567", K.PHONE, "+393331234567")
    assert mentions("(+39) 333.123.4567", K.PHONE, "+393331234567")
    assert not mentions("+44 (333) 1234567", K.PHONE, "+393331234567")
    assert not mentions("+44 - 333 1234567", K.PHONE, "+393331234567")
    for text in ("'bo@x.it'", "/bo@x.it", "['bo@x.it']", "x!bo@x.it"):
        assert mentions(text, K.EMAIL, "bo@x.it"), text
    assert not mentions("a.bo@x.it", K.EMAIL, "bo@x.it")
    assert mentions("Bo@X.It wrote", K.EMAIL, "bo@x.it")
