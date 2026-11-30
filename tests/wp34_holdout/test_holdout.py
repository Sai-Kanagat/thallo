from __future__ import annotations

from datetime import timedelta
from decimal import Decimal

import pytest

from thallo.contracts.enums import CampaignRole
from thallo.contracts.ids import new_id
from thallo.contracts.models import Campaign, SpendSnapshot
from thallo.extensions.holdout import HoldoutError, Holdouts, Mode, assign, bootstrap_lift
from thallo.extensions.holdout.stats import Lift
from thallo.reports import tables
from thallo.reports.authority import NO_STATE

REGIONS = [f"R{i}" for i in range(12)]
WEEKS = [f"2026-W{n:02d}" for n in range(30, 42)]


def _setup(mem, spend="1500.00"):
    clock = mem.clock
    with mem.backend.tenant(mem.tenant.id) as tx:
        now = clock.now()
        camp = tx.insert(Campaign(id=new_id(clock), created_at=now, tenant_id=mem.tenant.id, platform="meta",
                                  name="C", role=CampaignRole.LOCAL_SOCIAL))
        day = now.date() - timedelta(days=5)
        tx.insert(SpendSnapshot(id=new_id(clock), created_at=now, tenant_id=mem.tenant.id, campaign_id=camp.id,
                                day=day, spend=Decimal(spend), pulled_at=now))
    return camp.id, now.date()


def _create(h, mem, camp, today, **kw):
    args = dict(campaign_id=camp, mode=Mode.REGION, units=REGIONS, start_day=today, end_day=today + timedelta(days=28),
                seed=7, created_by=mem.founder.id)
    return h.create(**{**args, **kw})


def _fill(h, e, mem, lift=2.0, spend="200.00"):
    for i, (unit, arm) in enumerate(sorted(e.assignment.items())):
        base = 10 + (i % 3)
        h.observe(e.id, unit_key=unit, spend=Decimal(spend) if arm == "exposed" else Decimal(0),
                  outcomes=Decimal(base + (lift if arm == "exposed" else 0)), recorded_by=mem.founder.id)


def test_lift_comes_with_an_interval_and_is_deterministic(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        e = _create(h, mem, camp, today)
        _fill(h, e, mem)
        a, b = h.report(e.id), h.report(e.id)
    assert a == b and isinstance(a, Lift)
    assert a.low <= a.absolute <= a.high and a.low > 0
    assert a.relative is not None and a.relative_low <= a.relative <= a.relative_high
    assert a.exposed_units + a.holdout_units == 12 and a.seed == 7


def test_a_different_seed_gives_a_different_split_and_the_same_seed_the_same(mem):
    assert assign(REGIONS, holdout_share=0.3, seed=1) == assign(REGIONS, holdout_share=0.3, seed=1)
    assert assign(REGIONS, holdout_share=0.3, seed=1) != assign(REGIONS, holdout_share=0.3, seed=2)
    arms = assign(REGIONS, holdout_share=0.3, seed=1)
    assert 2 <= list(arms.values()).count("holdout") <= 10


def test_refuses_to_start_below_the_spend_floor(mem):
    camp, today = _setup(mem, spend="999.99")
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        with pytest.raises(HoldoutError) as err:
            _create(h, mem, camp, today)
        assert err.value.code == "below_spend_floor"
        assert _create(h, mem, camp, today, spend_floor=Decimal("500")).mode is Mode.REGION


def test_spend_outside_the_lookback_does_not_count(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        with pytest.raises(HoldoutError) as err:
            _create(h, mem, camp, today + timedelta(days=60))
        assert err.value.code == "below_spend_floor"


def test_refuses_to_report_when_exposed_spend_is_below_the_floor(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        e = _create(h, mem, camp, today, spend_floor=Decimal("1000"))
        _fill(h, e, mem, spend="10.00")
        with pytest.raises(HoldoutError) as err:
            h.report(e.id)
        assert err.value.code == "below_spend_floor"


def test_refuses_on_too_little_data(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        with pytest.raises(HoldoutError) as few:
            _create(h, mem, camp, today, units=REGIONS[:5])
        assert few.value.code == "not_enough_data"
        with pytest.raises(HoldoutError) as low:
            _create(h, mem, camp, today, min_units=2)
        assert low.value.code == "bad_setting"
        e = _create(h, mem, camp, today)
        for unit, arm in list(e.assignment.items())[:3]:
            h.observe(e.id, unit_key=unit, spend=Decimal(0), outcomes=Decimal(1), recorded_by=mem.founder.id) \
                if arm == "holdout" else None
        with pytest.raises(HoldoutError) as rep:
            h.report(e.id)
        assert rep.value.code == "not_enough_data"


def test_a_held_out_unit_with_spend_is_contaminated_and_units_count_once(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        e = _create(h, mem, camp, today)
        held = next(u for u, a in e.assignment.items() if a == "holdout")
        with pytest.raises(HoldoutError) as err:
            h.observe(e.id, unit_key=held, spend=Decimal(1), outcomes=Decimal(1), recorded_by=mem.founder.id)
        assert err.value.code == "contaminated"
        h.observe(e.id, unit_key=held, spend=Decimal(0), outcomes=Decimal(1), recorded_by=mem.founder.id)
        with pytest.raises(HoldoutError) as dup:
            h.observe(e.id, unit_key=held, spend=Decimal(0), outcomes=Decimal(1), recorded_by=mem.founder.id)
        assert dup.value.code == "duplicate"
        with pytest.raises(HoldoutError) as other:
            h.observe(e.id, unit_key="ZZ", spend=Decimal(0), outcomes=Decimal(1), recorded_by=mem.founder.id)
        assert other.value.code == "bad_unit"


def test_week_mode_checks_week_keys_and_works(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        h = Holdouts(tx, mem.tenant.id, mem.clock)
        with pytest.raises(HoldoutError) as err:
            _create(h, mem, camp, today, mode=Mode.WEEK, units=REGIONS)
        assert err.value.code == "bad_unit"
        e = _create(h, mem, camp, today, mode=Mode.WEEK, units=WEEKS)
        _fill(h, e, mem)
        assert h.report(e.id).absolute > 0


def test_a_zero_baseline_gives_no_relative_lift_but_keeps_the_interval():
    lift = bootstrap_lift([3.0, 4.0, 5.0, 4.0], [0.0, 0.0, 0.0, 0.0], seed=3)
    assert lift.relative is None and lift.relative_low is None and lift.low <= lift.high


def test_a_lift_cannot_be_built_without_its_interval():
    with pytest.raises(TypeError):
        Lift(absolute=1.0)  # type: ignore[call-arg]
    with pytest.raises(ValueError):
        Lift(1.0, 2.0, 1.0, None, None, None, 4, 4, 0.95, 1)


def test_no_effect_data_has_an_interval_that_covers_zero():
    lift = bootstrap_lift([10, 12, 11, 9, 10, 13], [10, 11, 12, 9, 11, 10], seed=5)
    assert lift.low < 0 < lift.high


def test_unauthorised_user_is_refused(mem):
    camp, today = _setup(mem)
    with mem.backend.tenant(mem.tenant.id) as tx:
        with pytest.raises(HoldoutError) as err:
            _create(Holdouts(tx, mem.tenant.id, mem.clock), mem, camp, today, created_by=new_id(mem.clock))
        assert err.value.code == "not_allowed"


def test_tables_are_classified():
    assert {"holdout_experiment", "holdout_observation"} <= set(tables.EXPORTED)
    assert tables.EXPORTED.index("holdout_experiment") < tables.EXPORTED.index("holdout_observation")
    assert {"holdout_experiment", "holdout_observation"} <= set(NO_STATE)
