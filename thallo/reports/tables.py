"""Which tenant tables the client export carries, and which it leaves out and why.

`EXPORTED` is an explicit list, parents before children (the order a restore inserts in; a test
checks it against the foreign keys in `db/migrations`). `EXCLUDED` names every other tenant table
with a reason. `ARCHIVE_ONLY` tables are written to the export and checked, but never inserted
into another client (the audit chain is bound to its tenant id and cannot be moved).

`undeclared()` finds tenant tables at runtime (row models in code, `CREATE TABLE ... tenant_id`
in the migrations, and a live database when given a connection) that appear in neither list. The
completeness test fails on any of them, except tables created by migrations numbered
TOLERATED_FROM or higher (other packages building at the same time); those are listed as
`pending` and the integration task adds their entries.
"""
from __future__ import annotations

import importlib
import pkgutil
import re
from pathlib import Path

EXPORTED: tuple[str, ...] = (
    "account", "campaign", "play", "growth_model", "pillar", "idea", "brief", "asset", "bundle", "variant", "ad",
    "app_user", "approval", "audit_log", "autonomy_state", "blind_item", "blind_score", "person", "tracked_link",
    "touch", "lead", "booking", "breaker_trip", "consent", "deal", "proof_grant", "media", "source", "buyer_note",
    "capture_question", "capture_answer", "channel_account", "check_result", "claim", "consent_recipient",
    "cost_cap", "cost_ledger", "crm_sync_record", "decision_proposal", "edit", "engage_item", "eval_run",
    "event_log", "forecast", "forecast_head", "forecast_score", "founder_post", "signal", "idea_signal", "incident",
    "lead_action", "lead_contact_candidate", "message_template", "lead_desk_setting", "message",
    "lead_message_send", "media_file", "publication", "metric_snapshot", "newsletter_issue", "newsletter_subscriber",
    "newsletter_delivery", "nurture_sequence", "nurture_enrolment", "nurture_step_draft", "outcome", "plan_slot",
    "planner_mirror", "planner_week", "planner_slot", "prompt_version", "proof_ask", "proof_piece", "proof_flag",
    "proof_material", "region_policy", "rule_proposal", "regression_case", "report_receipt", "shot_request",
    "spend_proposal", "spend_snapshot", "tracking_code", "trust_audit_sentence", "trust_canary", "trust_item",
    "trust_task", "variant_claim", "variant_media", "voice_rule",
    "claim_pack_import", "gbp_inbox_item", "gbp_reply_draft", "gbp_profile_proposal", "gbp_decision", "page_brief",
    "signal_pull", "concierge_setting", "concierge_topic", "ad_consent",
    "ad_spend_import", "ad_change", "holdout_experiment", "holdout_observation",
    "billing_rate", "billing_statement", "billing_line",
    "panel_round", "panel_head", "panel_score",
    "counterfactual_run", "counterfactual_evidence",
    "erasure_request", "erasure_log", "retention_policy",
)

ARCHIVE_ONLY: dict[str, str] = {
    "audit_log": "hash-chained to its own tenant id and row ids; exported and verified, never inserted elsewhere",
    "gbp_decision": "a past approval of a Business Profile post; exported as history, never restored, so it cannot "
                    "authorise a post for the restored client",
    "billing_rate": "a rate the old client agreed; exported as history, never restored, so it cannot price the "
                    "restored client",
    "billing_statement": "an issued bill of the old client; exported as history, never restored, so it cannot be "
                         "issued again or owed by the restored client",
    "billing_line": "links to approvals, publications and bookings that are voided or not restored; archive only",
    "erasure_request": "a request about the old client's data subjects; exported as history, never restored: the "
                       "restored client has different rows and its own salt, so it proves nothing about them",
    "erasure_log": "proof that the old client's rows were pseudonymised; exported as history, never restored",
    "retention_policy": "the old client's periods; never restored, because a period is authority to pseudonymise "
                        "data and the restored client sets its own",
}

EXCLUDED: dict[str, str] = {
    "earned_reply_opt_in": "beta consent must be collected again for the destination tenant",
    "sales_quote": "customer quote and payment references stay with the originating tenant",
    "webinar_session": "active schedules are recreated by the receiving operator",
    "som_check": "provider observations are regenerated on the next scheduled check",
    "concierge_handover": "a visitor's contact and message, kept only to reply once and then erased; a copy would "
                          "outlive that consent",
    "counterfactual_link": "a private link's hash is a bearer credential; never exported, so a restored client "
                           "starts with no live link",
    "vault_secret": "encrypted secrets stay in the vault; never exported",
    "api_token": "bearer token hashes are credentials; never exported",
    "connection": "provider settings and secret references; the new client reconnects its own accounts",
    "connection_health": "live health of connections that are not exported",
    "health_run": "operational probe history of connections that are not exported",
    "token_warning": "expiry warnings for credentials that are not exported",
    "job": "the work queue; an imported job could run or send, so a restore starts with an empty queue",
    "event_delivery": "delivery state of outbox events; replaying it would fire hooks twice",
    "publication_send": "exactly-once send ledger; an imported row must never trigger or block a send",
    "ad_outcome_upload": "exactly-once ledger of uploads to ad platforms; an imported row must never block or stand in "
                         "for an upload",
    "cost_day_total": "derived by trigger from cost_ledger, rebuilt on import",
    "engine_claim": "legacy single-brand engine snapshot (WP-01 port), superseded by the contract tables",
    "engine_draft": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_entry": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_metric": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_passport": "legacy engine approval records; never restored, imported approvals authorise nothing",
    "engine_progress": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_score": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_sealed": "legacy single-brand engine snapshot, superseded by the contract tables",
    "engine_taste": "legacy single-brand engine snapshot, superseded by the contract tables",
    # Never tenant tables today; named so one can never be exported by accident later.
    "session": "login sessions; never exported",
    "signing_key": "gate signing keys; never exported",
}
SECRET_WORDS = re.compile(r"secret|session|signing|token|credential|password", re.I)
TOLERATED_FROM = 42  # migrations at or above this number may belong to packages built in parallel
OWN_MIGRATION = 45
MIGRATIONS = Path(__file__).resolve().parents[2] / "db" / "migrations"
_CREATE = re.compile(r"CREATE TABLE (?:IF NOT EXISTS )?(\w+)\s*\((.*?)\n\);", re.S)


def load_models() -> dict[str, type]:
    """Every row model in code, by table name, after importing every thallo module."""
    import thallo
    from thallo.contracts.models import Row

    for m in pkgutil.walk_packages(thallo.__path__, "thallo."):
        try:
            importlib.import_module(m.name)
        except ImportError as exc:  # only a missing OPTIONAL vendor package is tolerated; our own code must import
            if isinstance(exc, ModuleNotFoundError) and exc.name and not exc.name.startswith("thallo"):
                continue
            raise
            continue
    found: dict[str, type] = {}
    stack = list(Row.__subclasses__())
    while stack:
        cls = stack.pop()
        stack.extend(cls.__subclasses__())
        table = cls.__dict__.get("__table__")
        if table:
            found[table] = cls
    return found


def migration_tenant_tables(migrations: Path = MIGRATIONS) -> dict[str, int]:
    """Tables with a tenant_id column, by the number of the migration that creates them."""
    out: dict[str, int] = {}
    for f in sorted(migrations.glob("[0-9][0-9][0-9][0-9]_*.sql")):
        for m in _CREATE.finditer(f.read_text()):
            if "tenant_id" in m.group(2):
                out[m.group(1)] = int(f.name[:4])
    return out


def db_tenant_tables(conn) -> set[str]:  # noqa: ANN001
    rows = conn.execute("SELECT table_name FROM information_schema.columns WHERE table_schema = 'public' "
                        "AND column_name = 'tenant_id'").fetchall()
    return {r[0] for r in rows}


def undeclared(conn=None, migrations: Path = MIGRATIONS) -> tuple[list[str], list[str]]:  # noqa: ANN001
    """(failures, pending): tenant tables in neither list, and those tolerated as another package's."""
    from thallo.contracts.models import Tenant, TenantRow

    declared = set(EXPORTED) | set(EXCLUDED)
    created = migration_tenant_tables(migrations)
    found = set(created) | {t for t, c in load_models().items() if issubclass(c, TenantRow) and c is not Tenant}
    if conn is not None:
        found |= db_tenant_tables(conn)
    failures, pending = [], []
    for table in sorted(found - declared):
        number = created.get(table)
        parallel = number is not None and number >= TOLERATED_FROM and number != OWN_MIGRATION
        (pending if parallel else failures).append(table)
    return failures, pending


__all__ = ["ARCHIVE_ONLY", "EXCLUDED", "EXPORTED", "SECRET_WORDS", "db_tenant_tables", "load_models",
           "migration_tenant_tables", "undeclared"]
