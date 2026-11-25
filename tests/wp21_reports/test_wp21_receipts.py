"""Receipts: private by default, a person approves and publishes, the page reads only approved
and published fields, and no lead or contact data can reach it."""
# ruff: noqa: E501 - long fixture lines in tests
from __future__ import annotations

import re

import pytest

from tests.wp21_reports.conftest import Verifier, add_cost, add_lead, human, tx_of
from thallo.contracts.actors import AgentActor, HumanActor, HumanOnlyViolation
from thallo.reports import receipts as rc
from thallo.reports import targets as tg
from thallo.reports.records import ReceiptState, ReportReceipt, receipt_hash

V = Verifier()


def period(world) -> str:  # noqa: ANN001
    return tg.period_of(world.clock.now())


def test_drafts_are_private_and_the_page_is_empty(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "20")
        rows = rc.draft(tx, world.clock, period(world))
        assert len(rows) == 8 and all(r.state is ReceiptState.DRAFT for r in rows)
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert "Nothing has been published yet." in html and "Running cost" not in html


def test_only_a_person_can_approve_and_publish(world):
    with tx_of(world, world.a) as tx:
        rows = rc.draft(tx, world.clock, period(world))
        rid, sha = rows[0].id, rows[0].content_sha256
        for bad in (AgentActor(id="a"), HumanActor(id=world.a.founder.id, tenant_id=world.a.tenant.id,
                                                   session_id="not-live"),
                    HumanActor(id=world.b.founder.id, tenant_id=world.b.tenant.id, session_id="live-wp21")):
            with pytest.raises(HumanOnlyViolation):
                rc.approve(tx, world.clock, rid, content_sha256=sha, actor=bad, verifier=V)
        with pytest.raises(rc.ReceiptError):  # cannot publish a draft
            rc.publish(tx, world.clock, rid, content_sha256=sha, actor=human(world.a), verifier=V)
        rc.approve(tx, world.clock, rid, content_sha256=sha, actor=human(world.a), verifier=V)
        with pytest.raises(HumanOnlyViolation):
            rc.publish(tx, world.clock, rid, content_sha256=sha, actor=AgentActor(id="a"), verifier=V)
        row = rc.publish(tx, world.clock, rid, content_sha256=sha, actor=human(world.a), verifier=V)
        assert row.state is ReceiptState.PUBLISHED and row.published_by == world.a.founder.id


def test_page_shows_only_published_rows_misses_first_with_sample_size(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "150")  # T8 missed
        rows = {r.target: r for r in rc.draft(tx, world.clock, period(world))}
        for key in ("T8", "T1", "T2"):  # T1, T2 stay not enough data
            rc.approve(tx, world.clock, rows[key].id, content_sha256=rows[key].content_sha256, actor=human(world.a), verifier=V)
            rc.publish(tx, world.clock, rows[key].id, content_sha256=rows[key].content_sha256, actor=human(world.a), verifier=V)
        rc.approve(tx, world.clock, rows["T3"].id, content_sha256=rows["T3"].content_sha256, actor=human(world.a), verifier=V)  # approved, not published
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert html.index("Running cost") < html.index("Reviewer time")  # the miss comes first
    assert "Based on 1 case(s)" in html and "Method:" in html
    assert "Approved without edits" not in html  # approved but not published stays private
    assert "Nothing has been published" not in html


def test_page_never_carries_lead_or_contact_data(world):
    with tx_of(world, world.a) as tx:
        add_lead(tx, world, world.a, email="secret.person@example.test")
        add_cost(tx, world, world.a, "10")
        rows = rc.draft(tx, world.clock, period(world))
        for r in rows:
            rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
            rc.publish(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert "secret.person" not in html and "Private Person" not in html and "@" not in html
    assert not re.search(r"https?://", html)


def test_contact_like_text_cannot_enter_a_receipt():
    for bad in ("write to a@b.co", "call +39 333 1234567", "see https://x.test", "www.example.com"):
        with pytest.raises(ValueError):
            ReportReceipt(id="0192f0f0-0000-7000-8000-000000000001", created_at="2026-01-05T09:00:00Z",
                          tenant_id="0192f0f0-0000-7000-8000-000000000002", period="2026-01", target="T1",
                          label=bad, value_text="1", sample_size=1, method="m", verdict="met",
                          content_sha256="0" * 64)


def test_page_escapes_html(world):
    with tx_of(world, world.a) as tx:
        r = rc.draft(tx, world.clock, period(world))[0]
        tx.update(ReportReceipt, r.id, label="<script>alert(1)</script>",
                  content_sha256=receipt_hash(r.period, r.target, "<script>alert(1)</script>", r.value_text,
                                              r.sample_size, r.method, r.verdict.value, r.note))
        r = tx.get(ReportReceipt, r.id)  # the hash the person is shown is the current one
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        rc.publish(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert "<script>alert" not in html and "&lt;script&gt;" in html


def test_a_tampered_published_row_drops_off_the_page(world):
    with tx_of(world, world.a) as tx:
        r = rc.draft(tx, world.clock, period(world))[0]
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        rc.publish(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        tx.update(ReportReceipt, r.id, value_text="999 percent")  # changed after approval, hash not updated
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert "999 percent" not in html


def test_redraft_with_changed_figure_resets_to_private(world):
    with tx_of(world, world.a) as tx:
        rows = {r.target: r for r in rc.draft(tx, world.clock, period(world))}
        rc.approve(tx, world.clock, rows["T8"].id, content_sha256=rows["T8"].content_sha256, actor=human(world.a), verifier=V)
        rc.publish(tx, world.clock, rows["T8"].id, content_sha256=rows["T8"].content_sha256, actor=human(world.a), verifier=V)
        add_cost(tx, world, world.a, "33")  # the figure changes
        again = {r.target: r for r in rc.draft(tx, world.clock, period(world))}
    assert again["T8"].state is ReceiptState.DRAFT and again["T8"].published_by is None
    assert again["T1"].id == rows["T1"].id  # unchanged rows are kept


def test_withdraw_removes_from_page_and_receipts_stay_in_their_tenant(world):
    with tx_of(world, world.a) as tx:
        r = rc.draft(tx, world.clock, period(world))[0]
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        rc.publish(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        rc.withdraw(tx, world.clock, r.id, actor=human(world.a), verifier=V)
        assert "Nothing has been published yet." in rc.render_page(tx.list_all(ReportReceipt))
    with tx_of(world, world.b) as tx:
        assert tx.list_all(ReportReceipt) == []
        assert tx.get(ReportReceipt, r.id) is None


def test_approve_and_publish_refuse_a_hash_the_person_was_not_shown(world):
    with tx_of(world, world.a) as tx:
        r = rc.draft(tx, world.clock, period(world))[0]
        with pytest.raises(rc.ReceiptError, match="changed since it was shown"):
            rc.approve(tx, world.clock, r.id, content_sha256="0" * 64, actor=human(world.a), verifier=V)
        assert tx.get(ReportReceipt, r.id).state is ReceiptState.DRAFT
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        with pytest.raises(rc.ReceiptError, match="changed since it was shown"):
            rc.publish(tx, world.clock, r.id, content_sha256="f" * 64, actor=human(world.a), verifier=V)
        assert tx.get(ReportReceipt, r.id).state is ReceiptState.APPROVED


def test_a_redraft_between_showing_and_approving_cannot_be_approved(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "20")
        shown = {r.target: r for r in rc.draft(tx, world.clock, period(world))}["T8"]
        add_cost(tx, world, world.a, "30")  # the figure moves after the person looked
        rc.draft(tx, world.clock, period(world))
        now = tx.get(ReportReceipt, shown.id)
        assert now.content_sha256 != shown.content_sha256
        with pytest.raises(rc.ReceiptError):
            rc.approve(tx, world.clock, shown.id, content_sha256=shown.content_sha256, actor=human(world.a),
                       verifier=V)
        assert tx.get(ReportReceipt, shown.id).state is ReceiptState.DRAFT


def test_the_state_change_is_one_conditional_statement_so_a_stale_row_loses(world):
    """The row passed to the transition is a snapshot. If the stored row moved on, the change must not apply."""
    with tx_of(world, world.a) as tx:
        r = rc.draft(tx, world.clock, period(world))[0]
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        with pytest.raises(rc.ReceiptError, match="already acted on"):  # draft snapshot, but now approved
            rc._transition(tx, r, ReceiptState.DRAFT, r.content_sha256, state=ReceiptState.APPROVED,
                           approved_by=world.a.founder.id, approved_at=world.clock.now())


def test_the_page_has_no_uppercase_eyebrow_and_the_status_follows_the_value(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "150")
        r = {x.target: x for x in rc.draft(tx, world.clock, period(world))}["T8"]
        rc.approve(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        rc.publish(tx, world.clock, r.id, content_sha256=r.content_sha256, actor=human(world.a), verifier=V)
        html = rc.render_page(tx.list_all(ReportReceipt))
    assert "text-transform" not in html and "uppercase" not in html and "letter-spacing" not in html
    assert html.index("EUR 150.00") < html.index("Missed")  # status after the value, sentence case
    assert html.index("<h3>") < html.index("EUR 150.00")
