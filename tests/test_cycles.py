import datetime as dt

import pytest

from sedash.cycles import BillCycles

D = dt.date.fromisoformat


def span(c, day):
    return tuple(x.isoformat() for x in c.bill_of(D(day)))


def test_two_month_bills_count_the_12th_once():
    c = BillCycles({"start": "2026-10-12", "months": 2})
    assert span(c, "2026-10-12") == ("2026-10-12", "2026-12-11")
    assert span(c, "2026-12-11") == ("2026-10-12", "2026-12-11")
    assert span(c, "2026-12-12") == ("2026-12-12", "2027-02-11")   # crosses a year
    assert span(c, "2026-08-31") == ("2026-08-12", "2026-10-11")   # before the date entered


def test_corrected_date_moves_only_its_own_boundary():
    c = BillCycles({"start": "2026-10-12", "months": 2, "dates": ["2026-12-14"]})
    assert span(c, "2026-12-13") == ("2026-10-12", "2026-12-13")
    assert span(c, "2026-12-14") == ("2026-12-14", "2027-02-11")
    early = BillCycles({"start": "2026-10-12", "months": 2, "dates": ["2026-12-10"]})
    assert span(early, "2026-12-11") == ("2026-12-10", "2027-02-11")


def test_month_end_dates_clamp_without_drifting():
    c = BillCycles({"start": "2026-12-31", "months": 1})
    assert span(c, "2027-02-15") == ("2027-01-31", "2027-02-27")
    assert span(c, "2027-03-31") == ("2027-03-31", "2027-04-29")


def test_unconfigured_is_calendar_months():
    c = BillCycles()
    assert not c.configured
    assert span(c, "2026-12-25") == ("2026-12-01", "2026-12-31")


def test_every_day_belongs_to_exactly_one_bill():
    c = BillCycles({"start": "2026-10-12", "months": 2, "dates": ["2026-12-14", "2027-02-09"]})
    bills = c.between(D("2026-01-01"), D("2028-01-01"))
    for (_, end), (start, _) in zip(bills, bills[1:]):
        assert start == end + dt.timedelta(days=1)


def test_opening_balance_belongs_to_the_bill_containing_its_date():
    c = BillCycles({"start": "2026-10-12", "months": 2, "opening": {"date": "2026-12-12", "kwh": {"Base": 5, "Low Peak": 0}}})
    assert c.opening_for(D("2026-12-12")) == {"Base": 5000.0}
    assert c.opening_for(D("2026-10-12")) is None


@pytest.mark.parametrize("bad, msg", [
    ({"start": "nope"}, "first bill date"),
    ({"start": "2026-10-12", "months": 0}, "months"),
    ({"start": "2026-10-12", "months": 2, "dates": ["2026-11-12"]}, "too far"),
    ({"start": "2026-10-12", "months": 2, "dates": ["2026-12-10", "2026-12-14"]}, "same bill"),
    ({"start": "2026-10-12", "opening": {"date": "2026-10-12", "kwh": {"Base": -1}}}, "bank balance"),
    ({"start": "2026-10-12", "opening": {"date": "2026-10-12", "kwh": {"Base": float("nan")}}}, "bank balance"),
])
def test_validation_is_readable(bad, msg):
    with pytest.raises(ValueError, match=msg):
        BillCycles(bad)
