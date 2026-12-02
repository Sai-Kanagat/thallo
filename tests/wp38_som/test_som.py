from datetime import timedelta
from unittest.mock import Mock

import pytest

from thallo.contracts.clock import FAKE_EPOCH, FakeClock
from thallo.extensions.som import Tracker, record_check, score


@pytest.fixture
def tracker():
    return Tracker("fixture model", ("Who leads?", "Who else?"), "Café Lab", ("Acme",), FAKE_EPOCH)


def test_mentions_use_normalized_whole_names(tracker):
    assert score(tracker, {"Who else?": "Acme and Acme.", "Who leads?": "CAFÉ  LAB; Acmeville"}) == [
        {"question": "Who leads?", "brand_mentioned": True, "competitors": {"Acme": False}},
        {"question": "Who else?", "brand_mentioned": False, "competitors": {"Acme": True}},
    ]
    with pytest.raises(ValueError):
        score(tracker, {"Who leads?": "Café Lab"})


def test_schedule_and_retry(tracker):
    clock = FakeClock(FAKE_EPOCH - timedelta(days=1))
    tx = Mock(clock=clock, now=clock.now, tenant_id="tenant")
    assert tracker.current_slot(clock) is None
    assert not record_check(tx, tracker, FAKE_EPOCH, {})
    tx.execute.assert_not_called()

    clock.advance(days=1)
    answers = dict.fromkeys(tracker.questions, "Café Lab")
    tx.execute.return_value.rowcount = 1
    assert record_check(tx, tracker, FAKE_EPOCH, answers)
    sql, params = tx.execute.call_args.args
    assert "ON CONFLICT (tenant_id, tracker_key, scheduled_at) DO NOTHING" in sql
    assert params[:4] == ("tenant", tracker.key, FAKE_EPOCH, FAKE_EPOCH)
    assert params[-1].obj == score(tracker, answers)

    tx.execute.return_value.rowcount = 0
    assert not record_check(tx, tracker, FAKE_EPOCH, answers)
    clock.advance(days=8)
    assert tracker.current_slot(clock) == FAKE_EPOCH + timedelta(days=7)
    assert not record_check(tx, tracker, FAKE_EPOCH, answers)
    assert tx.execute.call_count == 2
