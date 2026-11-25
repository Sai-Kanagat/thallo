from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from thallo.ads import csvio, rules
from thallo.contracts.clock import FAKE_EPOCH
from thallo.contracts.enums import CampaignRole
from thallo.reports import authority as au
from thallo.reports import tables as tb

DAY = date(2026, 1, 5)
HEAD = "date,campaign_id,currency,spend,impressions,clicks\n"


def parse(text):
    return csvio.parse_spend(text if isinstance(text, bytes) else text.encode(), currency="EUR", today=DAY)


def test_a_good_file_keeps_missing_as_missing():
    (r,) = parse("\ufeff" + HEAD + "2026-01-04,123,EUR,12.50,,7\n")
    assert r.spend == D("12.50") and r.impressions is None and r.clicks == 7


@pytest.mark.parametrize("row", [
    "2026-01-06,123,EUR,1,,", "2020-01-01,123,EUR,1,,", "2026-13-01,123,EUR,1,,", "05/01/2026,123,EUR,1,,",
    "2026-01-04,=1+1,EUR,1,,", "2026-01-04,123,USD,1,,", "2026-01-04,123,EUR,-1,,", "2026-01-04,123,EUR,NaN,,",
    "2026-01-04,123,EUR,1e5,,", "2026-01-04,123,EUR,Infinity,,", "2026-01-04,123,EUR,1.5,-3,",
    "2026-01-04,123,EUR,1,2", "2026-01-04,123,EUR,\u0661,,", '2026-01-04,"123,EUR,1,,',
    "2026-01-04," + "1" * 200 + ",EUR,1,,",
])
def test_one_bad_row_refuses_the_file_without_quoting_it(row):
    with pytest.raises(csvio.CsvRefused) as e:
        parse(HEAD + "2026-01-03,123,EUR,1,,\n" + row + "\n")
    assert "=1+1" not in str(e.value) and "NaN" not in str(e.value)


@pytest.mark.parametrize("data", [
    b"", HEAD.encode(), b"date,campaign_id,currency,spend,budget\n2026-01-04,1,EUR,1,5\n", b"\xff\xfe", b"a\x00b",
    (HEAD + "2026-01-04,1,EUR,1,,\n" * 2).encode(), b"x" * (csvio.MAX_BYTES + 1),
    (HEAD + "\n".join(f"2026-01-04,c{i},EUR,1,," for i in range(csvio.MAX_ROWS + 1))).encode(),
])
def test_whole_file_refusals(data):
    with pytest.raises(csvio.CsvRefused):
        parse(data)


@pytest.mark.parametrize("v", ["=1", "+1", "-1", "@x", "  =1", "\t=1", "\r\n=1"])
def test_export_cells_are_never_formulas(v):
    assert csvio.safe_cell(v).startswith("'")


def test_stop_pacing_and_steps():
    assert rules.should_stop(D(90), 0, D(30)) and not rules.should_stop(D("89.99"), 0, D(30))
    assert not rules.should_stop(D(900), 1, D(30)) and not rules.should_stop(D(900), 0, None)
    assert rules.over_pace(D("15.01"), D(10)) and not rules.over_pace(D(15), D(10)) and rules.over_pace(D(1), None)
    now = FAKE_EPOCH
    h = [(now - timedelta(days=3), D(10)), (now - timedelta(days=2), D(12)), (now - timedelta(days=1), D(0))]
    assert rules.step_problem(D(12), h, now) is None  # a pause or a raise inside the week does not reset the base
    assert rules.step_problem(D("12.01"), h, now) and rules.step_problem(D(500), [], now) is None
    assert rules.retargeting_problem(CampaignRole.RETARGETING, D(21), D(80))
    assert rules.retargeting_problem(CampaignRole.RETARGETING, D(20), D(80)) is None


def test_wp21_classifies_every_new_table_and_imports_authorise_nothing():
    failures, pending = tb.undeclared()
    assert not [t for t in failures + pending if t.startswith("ad_")]
    assert {"ad_consent", "ad_spend_import", "ad_change"} <= set(tb.EXPORTED) and "ad_outcome_upload" in tb.EXCLUDED
    for table, row in (("ad_consent", {"withdrawn_at": None}), ("ad_change", {"status": "open"})):
        out = au.neutralise(table, row, "t", FAKE_EPOCH)
        assert out.get("withdrawn_at") or out.get("status") == "cancelled"
