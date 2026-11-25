"""The eight targets: method, sample size, honest 'not enough data', misses first, isolation."""
from __future__ import annotations

from types import SimpleNamespace

from tests.wp21_reports.conftest import add_approvals, add_cost, add_lead, add_sentences, tx_of
from thallo.reports import memo as memo_mod
from thallo.reports import targets as tg
from thallo.reports.records import Verdict


def period(world) -> str:  # noqa: ANN001
    return tg.period_of(world.clock.now())


def by_key(items):  # noqa: ANN001, ANN201
    return {t.key: t for t in items}


def test_empty_client_gives_eight_honest_not_enough_data(world):
    with tx_of(world, world.a) as tx:
        items = tg.compute(tx, world.clock.now(), period(world))
    assert sorted(t.key for t in items) == [f"T{i}" for i in range(1, 9)]
    for t in items:
        assert t.status == tg.NOT_ENOUGH and t.value is None and t.value_text == "Not enough data"
        assert t.verdict is Verdict.NOT_ENOUGH_DATA
        assert t.method and t.min_n >= 1 and t.n_unit and t.n < t.min_n
        assert "Needs at least" in t.note


def test_every_target_names_method_and_sample_size(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "12.50")
        rows = [t.as_dict() for t in tg.compute(tx, world.clock.now(), period(world))]
    for r in rows:
        assert r["method"] and "sample_size" in r and "sample_unit" in r and "min_sample" in r


def test_t8_sums_the_ledger_and_a_miss_is_listed_first(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "60")
        add_cost(tx, world, world.a, "55.25")
        items = tg.compute(tx, world.clock.now(), period(world))
    t8 = by_key(items)["T8"]
    assert t8.value == 115.25 and t8.verdict is Verdict.MISSED and t8.n == 2
    assert items[0].key == "T8"


def test_t8_is_not_met_while_the_month_is_running_but_met_once_it_ends(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "40")
        running = by_key(tg.compute(tx, world.clock.now(), period(world)))["T8"]
        assert running.verdict is Verdict.NOT_ENOUGH_DATA and "cannot be called met" in running.note
        assert running.value == 40.0 and running.status == tg.MEASURED  # the figure is still shown
        add_cost(tx, world, world.a, "70")  # exceeded: a miss may be called at once
        assert by_key(tg.compute(tx, world.clock.now(), period(world)))["T8"].verdict is Verdict.MISSED
    with tx_of(world, world.b) as tx:
        add_cost(tx, world, world.b, "40")
        p = period(world)
        world.clock.advance(days=40)  # the month is over
        done = by_key(tg.compute(tx, world.clock.now(), p))["T8"]
    assert done.verdict is Verdict.MET and "still running" not in (done.note or "")


def test_t4_small_sample_never_claims_the_goal(world):
    with tx_of(world, world.a) as tx:
        add_sentences(tx, world, world.a, 19)
        assert by_key(tg.compute(tx, world.clock.now(), period(world)))["T4"].status == tg.NOT_ENOUGH
    # 20 clean sentences is measured but cannot show "under 1%"
    with tx_of(world, world.b) as tx:
        add_sentences(tx, world, world.b, 20)
        t4 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T4"]
    assert t4.status == tg.MEASURED and t4.value == 0.0 and t4.n == 20
    assert t4.verdict is Verdict.NOT_ENOUGH_DATA and t4.bound == "13.9%"
    assert "300" in t4.note


def test_t4_misses_when_errors_are_found(world):
    with tx_of(world, world.a) as tx:
        add_sentences(tx, world, world.a, 20, wrong=3)
        t4 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T4"]
    assert t4.verdict is Verdict.MISSED and t4.value == 0.15


def test_t1_minutes_a_week_from_seconds_on_screen(world):
    with tx_of(world, world.a) as tx:
        add_approvals(tx, world, world.a, 4, 300)
        assert by_key(tg.compute(tx, world.clock.now(), period(world)))["T1"].status == tg.NOT_ENOUGH
        add_approvals(tx, world, world.a, 2, 300)
        t1 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T1"]
    assert t1.status == tg.MEASURED and t1.n == 6 and t1.value is not None and t1.value > 0


def test_t3_never_appears_without_outcome_per_piece(world):
    with tx_of(world, world.a) as tx:
        add_approvals(tx, world, world.a, 1, 30)  # one approval of the seeded bundle: one variant
        t3 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T3"]
    assert t3.status == tg.NOT_ENOUGH  # one piece is under the small-sample floor


def test_t3_pairs_each_piece_with_its_outcome(world):
    import hashlib
    from datetime import timedelta

    from tests.wp21_reports.conftest import nid
    from thallo.contracts.enums import ApprovalMethod, ApprovalSubject
    from thallo.contracts.models import Approval, Variant
    with tx_of(world, world.a) as tx:
        bundle = tx.get(Variant, world.a.variant_id).bundle_id
        for _ in range(8):
            now = world.clock.now()
            tx.insert(Approval(id=nid(world), created_at=now, tenant_id=world.a.tenant.id,
                               subject_kind=ApprovalSubject.BUNDLE, subject_id=bundle,
                               content_hash=hashlib.sha256(b"y").hexdigest(), approver_id=world.a.founder.id,
                               method=ApprovalMethod.PER_BUNDLE, approved_at=now, expires_at=now + timedelta(days=1)))
        # the same variant eight times over is one piece per approval row: the view must still pair each
        t3 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T3"]
    assert t3.status == tg.MEASURED and t3.n == 8
    assert all(p["outcome"] == "outcome missing" for p in t3.detail["pieces"])
    assert "0 of 8 pieces have a measured outcome" in t3.note


def test_t6_t7_need_spend_and_ad_leads(world):
    with tx_of(world, world.a) as tx:
        for _ in range(10):
            add_lead(tx, world, world.a)  # no ad on the first touch: not attributable
        items = by_key(tg.compute(tx, world.clock.now(), period(world)))
    assert items["T7"].status == tg.NOT_ENOUGH and items["T6"].status == tg.NOT_ENOUGH
    assert "No ad spend recorded." in items["T7"].note


def test_targets_never_cross_tenants(world):
    with tx_of(world, world.b) as tx:
        add_cost(tx, world, world.b, "500")
    with tx_of(world, world.a) as tx:
        t8 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T8"]
    assert t8.status == tg.NOT_ENOUGH and t8.n == 0


def test_memo_lists_misses_first_and_carries_method(world):
    with tx_of(world, world.a) as tx:
        add_cost(tx, world, world.a, "150")
        out = memo_mod.build(tx, world.clock.now(), period(world))
    assert out["sections"][0]["title"] == "Misses first"
    assert out["sections"][0]["lines"][0].startswith("T8 Running cost: EUR 150.00")
    assert "Method:" in out["text"] and "\u2014" not in out["text"] and "\u2013" not in out["text"]
    assert out["text"].startswith(f"Monthly memo, {period(world)}")


def test_period_helpers():
    assert tg.previous_period("2026-01") == "2025-12" and tg.previous_period("2026-03") == "2026-02"
    s, e = tg.parse_period("2026-12")
    assert e.year == 2027 and e.month == 1


def test_trend_verdicts_need_a_measured_previous_month():
    def t(key, value):  # noqa: ANN001, ANN202
        return tg.Target(key, "n", "g", value, "v", 10, "u", 1, "m", tg.MEASURED, Verdict.NO_GOAL)

    cur = t("T3", 0.6)
    tg._trend(cur, t("T3", 0.5))
    assert cur.verdict is Verdict.MET and cur.previous == 0.5  # rising is good
    cur = t("T7", 12.0)
    tg._trend(cur, t("T7", 10.0))
    assert cur.verdict is Verdict.MISSED  # cost per lead rose
    cur = t("T7", 8.0)
    tg._trend(cur, tg.Target("T7", "n", "g", None, "x", 0, "u", 1, "m", tg.NOT_ENOUGH, Verdict.NOT_ENOUGH_DATA))
    assert cur.verdict is Verdict.NO_GOAL and "no trend yet" in cur.note


def test_t1_says_how_many_approvals_had_no_timing(world):
    with tx_of(world, world.a) as tx:
        add_approvals(tx, world, world.a, 5, 120)
        add_approvals(tx, world, world.a, 2, None)
        t1 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T1"]
    assert t1.status == tg.MEASURED and t1.n == 5
    assert t1.detail == {"approvals_without_timing": 2, "approvals": 7}
    assert "2 of 7 approvals had no timing" in t1.note
    with tx_of(world, world.b) as tx:  # also when there are too few timed ones to report a figure
        add_approvals(tx, world, world.b, 1, None)
        t1 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T1"]
    assert t1.status == tg.NOT_ENOUGH and "1 of 1 approvals had no timing" in t1.note


def gbp_world(world):  # noqa: ANN001, ANN201
    from tests.wp21_reports.conftest import add_user, new_tenant
    gbp = new_tenant(world, "Pound", currency="GBP")
    with world.svc.backend.tenant(gbp.id) as tx:
        user = add_user(tx, world, gbp, world.a.founder.identity_id)
    return gbp, user


def test_t6_uses_the_tenant_currency_and_recorded_amounts_only(world):
    from tests.wp21_reports.conftest import seed_ads
    gbp, user = gbp_world(world)
    with world.svc.backend.tenant(gbp.id) as tx:
        seed_ads(tx, world, gbp, user, ["100", "100", "100", "100", "100", None, None], spend="50")
        t6 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T6"]
    assert t6.status == tg.MEASURED and t6.n == 5  # the two without an amount are not counted as revenue
    assert t6.value == 10.0  # 500 / 50, never the 9999 deal value
    assert t6.value_text == "GBP 10.00 back per GBP 1 of ad spend" and "EUR" not in t6.value_text
    assert t6.detail["won_amount_missing"] == 2 and t6.detail["currency"] == "GBP"
    assert "2 won deal(s) from ads have no recorded amount" in t6.note
    assert not any(k.endswith("_eur") for k in t6.detail)


def test_t6_with_only_missing_amounts_has_no_figure(world):
    from tests.wp21_reports.conftest import seed_ads
    gbp, user = gbp_world(world)
    with world.svc.backend.tenant(gbp.id) as tx:
        seed_ads(tx, world, gbp, user, [None] * 6, spend="50")
        t6 = by_key(tg.compute(tx, world.clock.now(), period(world)))["T6"]
    assert t6.status == tg.NOT_ENOUGH and t6.value is None and t6.detail["won_amount_missing"] == 6


def test_t7_uses_the_tenant_currency_and_t8_stays_euro(world):
    from tests.wp21_reports.conftest import seed_ads
    gbp, user = gbp_world(world)
    with world.svc.backend.tenant(gbp.id) as tx:
        seed_ads(tx, world, gbp, user, ["10"] * 10, spend="100")
        add_cost(tx, world, SimpleNamespace(tenant=gbp), "3")
        items = by_key(tg.compute(tx, world.clock.now(), period(world)))
    t7 = items["T7"]
    assert t7.status == tg.MEASURED and t7.value_text == "GBP 10.00 per lead"
    assert "spend" in t7.detail and "spend_eur" not in t7.detail and t7.detail["currency"] == "GBP"
    assert "GBP" in t7.method and items["T8"].value_text == "EUR 3.00"
