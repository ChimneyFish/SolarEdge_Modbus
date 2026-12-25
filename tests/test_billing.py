"""Bills that follow the utility's dates: settlement, the kWh bank and what must stay out of both."""
import datetime as dt
import time

import pytest

from sedash.analytics import Analytics
from sedash.cycles import BillCycles
from sedash.presets import PRESETS
from sedash.store import Bucket, Store
from sedash.tariff import Tariff

LADWP = PRESETS[0]["tariff"]
TWO_MONTHS = {"start": "2026-08-12", "months": 2}


def put(store, day, hour, pv=1000.0, **wh):
    """One 5-minute rollup at a local hour. Weekdays: 14 = High Peak, 11 = Low Peak, 22 = Base."""
    t = int(time.mktime((*dt.date.fromisoformat(day).timetuple()[:3], hour, 0, 0, 0, 0, -1)))
    b = Bucket(t)
    b.n, b.secs, b.metered_secs = 1, 300.0, 300.0
    b.e.update(wh)
    if pv is not None:
        b.add_values({"pv": pv, "ac_power": pv})
    store._write_bucket(b)
    store.db.commit()


@pytest.fixture
def store(tmp_path):
    s = Store(tmp_path / "h.db")
    yield s
    s.close()


def an(store, cycles=TWO_MONTHS, tariff=LADWP):
    return Analytics(store, Tariff(tariff), None, BillCycles(cycles))


def row(bill, name):
    return next(r for r in bill["rows"] if r["name"] == name)


def test_bank_settles_per_bill_not_per_calendar_month(store):
    put(store, "2026-08-20", 11, export_wh=30_000, solar_wh=30_000)   # Low Peak, first month of the bill
    put(store, "2026-09-21", 11, import_wh=20_000, home_wh=20_000)    # same bill, next calendar month
    put(store, "2026-10-13", 11, import_wh=25_000, home_wh=25_000)    # next bill
    a = an(store)
    first = a.bill("2026-08-12", "2026-10-11")
    assert row(first, "Low Peak")["billed_kwh"] == 0 and first["bank_out_kwh"] == {"Low Peak": 10.0}
    nxt = a.bill("2026-10-12", "2026-12-11")
    assert nxt["bank_in_kwh"] == {"Low Peak": 10.0}
    assert row(nxt, "Low Peak")["bank_used_kwh"] == 10 and row(nxt, "Low Peak")["billed_kwh"] == 15


def test_bank_never_pays_for_another_period(store):
    put(store, "2026-08-20", 14, export_wh=50_000)
    put(store, "2026-10-13", 22, import_wh=10_000, home_wh=10_000)
    b = an(store).bill("2026-10-12", "2026-12-11")
    assert row(b, "Base")["billed_kwh"] == 10 and b["bank_out_kwh"] == {"High Peak": 50.0}


def test_opening_balance_replaces_the_calculated_bank(store):
    put(store, "2026-08-20", 11, export_wh=30_000)
    put(store, "2026-10-13", 11, import_wh=25_000, home_wh=25_000)
    a = an(store, {**TWO_MONTHS, "opening": {"date": "2026-10-12", "kwh": {"Low Peak": 4}}})
    b = a.bill("2026-10-12", "2026-12-11")
    assert b["bank_in_kwh"] == {"Low Peak": 4.0} and row(b, "Low Peak")["billed_kwh"] == 21
    # also when the balance is older than any history
    a = an(store, {**TWO_MONTHS, "opening": {"date": "2026-06-12", "kwh": {"Low Peak": 7}}})
    assert a.bill("2026-08-12", "2026-10-11")["bank_out_kwh"] == {"Low Peak": 37.0}


def test_bills_match_the_bill_check_exactly(store):
    # rates change on Oct 1, inside the first bill
    put(store, "2026-09-21", 14, import_wh=9_000, home_wh=9_000)
    put(store, "2026-10-05", 14, export_wh=5_000)
    put(store, "2026-10-06", 11, export_wh=3_000)
    put(store, "2026-12-14", 22, import_wh=7_000, home_wh=7_000)
    put(store, "2027-01-04", 22, export_wh=2_000)
    a = an(store)
    out = a.bills("2026-08-12", "2027-02-11")
    assert [b["key"] for b in out["buckets"]] == ["2026-08-12", "2026-12-12"]
    for b in out["buckets"]:
        chk = a.bill(b["key"], b["end"])
        assert b["bill"] == chk["total_cost"] and b["rows"] == chk["rows"] and b["bank_out_kwh"] == chk["bank_out_kwh"]
    whole = a.energy("2026-08-12", "2026-10-11")
    assert whole["settled"] and whole["total"]["bill"] - whole["total"]["fixed_cost"] == \
        pytest.approx(a.bill("2026-08-12", "2026-10-11")["energy_cost"], abs=0.01)


def test_range_that_cuts_through_a_bill_has_no_net_bill(store):
    put(store, "2026-08-20", 11, export_wh=30_000)
    put(store, "2026-09-21", 11, import_wh=20_000, home_wh=20_000)
    sept = an(store).energy("2026-09-01", "2026-09-30")
    assert sept["settled"] is False and sept["total"]["bill"] is None
    assert sept["total"]["import_cost"] > 0 and sept["buckets"][0]["bill"] is None
    # without bill dates nothing changes: calendar months, always settled
    legacy = an(store, None).energy("2026-09-01", "2026-09-30")
    assert legacy["settled"] is True and legacy["total"]["bill"] is not None


def test_garage_data_changes_no_figure(store):
    put(store, "2026-08-20", 11, export_wh=3_000, import_wh=1_000, home_wh=9_000, solar_wh=11_000)
    a = an(store)
    before = (a.bill("2026-08-12", "2026-10-11"), a.energy("2026-08-12", "2026-10-11"), a.bills("2026-08-12", "2026-10-11"))
    t = int(time.mktime((2026, 8, 20, 11, 0, 0, 0, 0, -1)))
    store.garage_write(t, 10, 300, {"pv_wh": 99_000, "load_wh": 88_000, "batt_chg_wh": 0, "batt_dis_wh": 0})
    a = an(store)
    assert before == (a.bill("2026-08-12", "2026-10-11"), a.energy("2026-08-12", "2026-10-11"), a.bills("2026-08-12", "2026-10-11"))


def test_missing_solar_readings_are_reported(store):
    put(store, "2026-08-20", 11, pv=None, import_wh=1_000, home_wh=1_000)  # grid meter history only
    put(store, "2026-08-20", 14, pv=0.0, import_wh=1_000, home_wh=1_000)
    assert an(store).energy("2026-08-20", "2026-08-20")["total"]["solar_missing_pct"] == 50.0


def test_unpriced_hours():
    assert Tariff(LADWP).unpriced() == []
    gap = Tariff({"import": {"type": "tou", "rate": 0, "periods": [
        {"name": "Week", "rate": 0.3, "days": "weekdays", "start": "00:00", "end": "24:00"},
        {"name": "Weekend", "rate": 0.2, "days": "weekends", "start": "21:00", "end": "20:59"}]}})
    assert gap.unpriced() == [{"day": 5, "start": "00:00", "end": "21:00", "months": list(range(1, 13))}]
    free = Tariff({"import": {"type": "tou", "rate": 0.3, "periods": [
        {"name": "Free nights", "rate": 0, "days": "all", "start": "00:00", "end": "06:00"}]}})
    assert free.unpriced() == [] and Tariff().unpriced() == []


def test_year_net_bill_is_the_sum_of_its_bills(store):
    put(store, "2026-08-31", 22, import_wh=9_000, home_wh=9_000)   # history starts inside the first bill
    put(store, "2026-11-10", 22, import_wh=4_000, home_wh=4_000)
    a = an(store)
    year = a.energy("2026-01-01", "2026-12-31", "month")
    bills = a.bills("2026-01-01", "2026-12-31")["buckets"]
    if dt.date.today() <= dt.date(2026, 12, 31):  # later the year ends in the middle of a bill
        assert year["total"]["bill"] == pytest.approx(sum(b["bill"] for b in bills), abs=0.005)
        assert year["total"]["fixed_cost"] == pytest.approx(sum(b["fixed_cost"] for b in bills), abs=0.005)
    whole = a.energy("2026-08-31", "2026-12-11")["total"]
    assert whole["bill"] == pytest.approx(sum(b["bill"] for b in bills if b["closes"] <= "2026-12-11"), abs=0.005)
