import gzip
import time

import pytest

from sedash.analytics import Analytics
from sedash.store import BUCKET, Store, energy_step
from sedash.tariff import Tariff

DAY0 = time.mktime((2026, 7, 1, 0, 0, 0, 0, 0, -1))  # local midnight


def sample(t, **kw):
    s = {"t": t, "pv": None, "load": None, "grid": None, "battery": None, "soe": None, "ac_power": None,
         "produced_wh": None, "imported_wh": None, "exported_wh": None, "charged_wh": None, "discharged_wh": None}
    s.update(kw)
    return s


def test_energy_prefers_counters_over_power():
    a = sample(0, pv=1000, load=500, grid=500, ac_power=1000, produced_wh=1000, imported_wh=50, exported_wh=200)
    b = sample(3600, pv=1000, load=500, grid=500, ac_power=1000, produced_wh=2100, imported_wh=60, exported_wh=800)
    e, dt, metered, _ = energy_step(a, b)
    assert metered and dt == 3600
    assert e["solar_wh"] == 1100 and e["import_wh"] == 10 and e["export_wh"] == 600
    assert e["home_wh"] == 1100 + 10 - 600


def test_energy_integrates_without_counters_and_ignores_resets():
    a = sample(0, pv=1200, load=600, grid=-300, ac_power=1000)
    b = sample(60, pv=1200, load=600, grid=-300, ac_power=1000)
    e, _, metered, _ = energy_step(a, b)
    assert not metered
    assert e["solar_wh"] == pytest.approx(20) and e["import_wh"] == pytest.approx(5) and e["export_wh"] == 0
    # counter went backwards (meter swapped): falls back to power instead of negative energy
    c = sample(0, grid=-300, imported_wh=5_000_000, exported_wh=1)
    d = sample(60, grid=-300, imported_wh=10, exported_wh=1)
    e, _, metered, _ = energy_step(c, d)
    assert not metered and e["import_wh"] == pytest.approx(5)


def test_dc_battery_solar_from_counters():
    a = sample(0, soe=50, battery=0, produced_wh=1000, charged_wh=100, discharged_wh=100)
    b = sample(3600, soe=60, battery=0, produced_wh=1500, charged_wh=1100, discharged_wh=100)
    e, _, _, _ = energy_step(a, b)
    assert e["solar_wh"] == 500 + 1000 and e["charge_wh"] == 1000 and e["inverter_wh"] == 500


def feed(store, start, end, step=3.0, w=1200.0):
    t = start
    while t < end:
        store.add_sample(sample(t, pv=w, load=w / 2, grid=w / 2, ac_power=w, dc_power=w + 30, ac_voltage=240.0,
                                produced_wh=w * (t - DAY0) / 3600, exported_wh=w / 2 * (t - DAY0) / 3600,
                                imported_wh=0))
        t += step


def test_rollups_and_metered_totals(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 3600, DAY0 + 3 * 3600)
    rows = st.day_rows("2026-07-01")
    assert len(rows) == 24 and rows[0]["t"] == DAY0 + 3600
    assert sum(r["solar_wh"] for r in rows) == pytest.approx(2400, abs=5)
    assert sum(r["export_wh"] for r in rows) == pytest.approx(1200, abs=3)
    assert rows[3]["ac_voltage_max"] == 240.0 and rows[3]["pv"] == pytest.approx(1200)
    st.close()


def test_gap_is_filled_from_counters(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 3600, DAY0 + 3700)
    feed(st, DAY0 + 3 * 3600, DAY0 + 3 * 3600 + 100)  # 2 h outage: counters keep counting
    rows = st.day_rows("2026-07-01")
    total = sum(r["solar_wh"] for r in rows)
    assert total == pytest.approx(1200 * (2 * 3600 + 100) / 3600, rel=0.01)
    filled = [r for r in rows if r["fill_secs"] > 0]
    assert len(filled) >= 24 and all(r["n"] == 0 for r in filled[1:-1])
    st.close()


def test_restart_continues_counters_and_merges_bucket(tmp_path):
    p = tmp_path / "h.db"
    st = Store(p)
    feed(st, DAY0 + 3600, DAY0 + 3600 + 150)
    st.close()                             # stops mid-bucket
    st = Store(p)
    feed(st, DAY0 + 3600 + 200, DAY0 + 3600 + 600)
    rows = st.day_rows("2026-07-01")
    assert [r["t"] for r in rows] == [DAY0 + 3600, DAY0 + 3900]
    assert sum(r["solar_wh"] for r in rows) == pytest.approx(1200 * 597 / 3600, rel=0.01)
    st.close()


def test_csv_import_once(tmp_path):
    lines = ["t,pv,load,grid,battery,soe,ac_power,produced_wh,imported_wh,exported_wh"]
    for i in range(1200):
        t = DAY0 + 8 * 3600 + i * 3
        lines.append(f"{t},1000,400,600,,,1000,{1000 * i * 3 / 3600:.2f},0,{600 * i * 3 / 3600:.2f}")
    with gzip.open(tmp_path / "2026-07-01.csv.gz", "wt") as f:
        f.write("\n".join(lines) + "\n")
    st = Store(tmp_path / "history.db")
    assert st.import_csv_dir(tmp_path) == 1200
    assert st.import_csv_dir(tmp_path) == 0
    rows = st.day_rows("2026-07-01")
    assert sum(r["solar_wh"] for r in rows) == pytest.approx(1000 * 3597 / 3600, abs=2)
    st.close()


def test_analytics_costs_and_groups(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 12 * 3600, DAY0 + 13 * 3600, w=2000)          # exports 1 kWh at noon
    t = DAY0 + 18 * 3600
    for i in range(1201):                                           # imports 1 kWh in the evening
        st.add_sample(sample(t + i * 3, load=1000, grid=-1000, pv=0, ac_power=0))
    st.flush()
    tariff = Tariff({"import": {"type": "tou", "rate": 0.20, "periods": [
        {"name": "Peak", "rate": 0.50, "days": "all", "start": "16:00", "end": "21:00"}]},
        "export": {"mode": "net_billing", "rate": 0.05}, "fixed_daily": 1.0})
    an = Analytics(st, tariff, kwp=5.0)
    d = an.energy("2026-07-01", "2026-07-01", "day")
    tot = d["total"]
    assert tot["import_wh"] == pytest.approx(1000, abs=5)
    assert tot["import_cost"] == pytest.approx(0.50, abs=0.01)    # all at peak
    assert tot["export_credit"] == pytest.approx(0.05, abs=0.002)
    assert tot["bill"] == pytest.approx(0.50 - 0.05 + 1.0, abs=0.01)
    assert tot["specific_yield"] == pytest.approx(2.0 / 5.0, abs=0.01)
    peak = next(p for p in tot["tou"] if p["name"] == "Peak")
    assert peak["import_wh"] == pytest.approx(1000, abs=5)
    m = an.energy("2026-07-01", "2026-07-31", "month")
    assert [b["key"] for b in m["buckets"]] == ["2026-07"]
    st.close()


def test_net_metering_surplus_true_up(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 12 * 3600, DAY0 + 14 * 3600, w=2000)           # exports 2 kWh, imports nothing
    st.flush()
    tariff = Tariff({"import": {"rate": 0.30}, "export": {"mode": "net_metering", "surplus_rate": 0.05}})
    an = Analytics(st, tariff)
    day = an.energy("2026-07-01", "2026-07-31", "day")
    assert day["buckets"][0]["surplus_adjustment"] == 0              # days are shown before the true-up
    assert day["total"]["surplus_adjustment"] == pytest.approx(2 * 0.25, abs=0.01)
    month = an.energy("2026-07-01", "2026-07-31", "month")
    assert month["buckets"][0]["surplus_adjustment"] == pytest.approx(2 * 0.25, abs=0.01)
    st.close()


def test_net_metering_tou_match(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 12 * 3600, DAY0 + 13 * 3600, w=2000)           # exports 1 kWh at noon (Base)
    t = DAY0 + 18 * 3600
    for i in range(1201):                                           # imports 1 kWh in the evening (Peak)
        st.add_sample(sample(t + i * 3, load=1000, grid=-1000, pv=0, ac_power=0))
    st.flush()
    imp = {"type": "tou", "rate": 0.20, "periods": [
        {"name": "Peak", "rate": 0.50, "days": "all", "start": "16:00", "end": "21:00"}]}
    plain = Analytics(st, Tariff({"import": imp, "export": {"mode": "net_metering"}}))
    assert plain.energy("2026-07-01", "2026-07-31", "month")["total"]["surplus_adjustment"] == 0
    an = Analytics(st, Tariff({"import": imp, "export": {"mode": "net_metering", "tou_match": True}}))
    m = an.energy("2026-07-01", "2026-07-31", "month")
    tot = m["total"]
    assert m["tou_match"] is True
    # the Base export has no Base import to cancel, so it can't offset the Peak import: credit taken back
    assert tot["surplus_adjustment"] == pytest.approx(0.20, abs=0.005)
    assert tot["bill"] == pytest.approx(0.50, abs=0.01)
    assert m["buckets"][0]["surplus_adjustment"] == pytest.approx(0.20, abs=0.005)
    d = an.energy("2026-07-01", "2026-07-31", "day")
    base = next(p for p in d["total"]["tou"] if p["name"] == "Base")
    assert base["true_up"] == pytest.approx(0.20, abs=0.005)
    assert "true_up" not in next(p for p in d["total"]["tou"] if p["name"] == "Peak")
    st.close()


def test_gap_without_counters_stays_a_gap(tmp_path):
    st = Store(tmp_path / "h.db")
    st.add_sample(sample(DAY0 + 3600, pv=1000))
    st.add_sample(sample(DAY0 + 3 * 3600, pv=1000))
    rows = st.day_rows("2026-07-01")
    assert sum(r["fill_secs"] for r in rows) == 0 and sum(r["solar_wh"] for r in rows) == 0
    st.close()


def test_net_metering_bank_carries_peak_kwh_into_later_months(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 12 * 3600, DAY0 + 13 * 3600, w=2000)           # July 1: exports 1 kWh at noon (Peak)

    def use(t0):                                                    # imports 1 kWh over the following hour
        for i in range(1201):
            st.add_sample(sample(t0 + i * 3, load=1000, grid=-1000, pv=0, ac_power=0))
    use(DAY0 + 21 * 3600)                                           # July 1 21:00: 1 kWh Base
    aug = time.mktime((2026, 8, 3, 0, 0, 0, 0, 0, -1))
    use(aug + 18 * 3600)                                            # Aug 3 18:00: 1 kWh Peak
    st.flush()
    imp = {"type": "tou", "rate": 0.20, "periods": [
        {"name": "Peak", "rate": 0.50, "days": "all", "start": "12:00", "end": "20:00"}]}
    an = Analytics(st, Tariff({"import": imp, "export": {"mode": "net_metering", "tou_match": True, "netting": "bank"}}))
    jul = an.energy("2026-07-01", "2026-07-31", "month")["total"]
    # the Peak export can't pay for the Base import: its credit goes into the Peak bank
    assert jul["surplus_adjustment"] == pytest.approx(0.50, abs=0.01)
    assert jul["bill"] == pytest.approx(0.20, abs=0.01)
    assert jul["bank_wh"]["Peak"] == pytest.approx(1000, abs=20)
    # August alone still sees July's bank: the Peak import is paid from it
    augm = an.energy("2026-08-01", "2026-08-31", "month")["total"]
    assert augm["surplus_adjustment"] == pytest.approx(-0.50, abs=0.01)
    assert augm["bill"] == pytest.approx(0.0, abs=0.01)
    assert augm["bank_wh"] == {}
    both = an.energy("2026-07-01", "2026-08-31", "month")
    assert [b["surplus_adjustment"] for b in both["buckets"]] == [pytest.approx(0.5, abs=0.01), pytest.approx(-0.5, abs=0.01)]
    assert both["total"]["bill"] == pytest.approx(0.20, abs=0.02)
    st.close()


def test_bill_check_nets_each_tou_period_over_the_range(tmp_path):
    st = Store(tmp_path / "h.db")
    feed(st, DAY0 + 12 * 3600, DAY0 + 13 * 3600, w=2000)           # July 1: exports 1 kWh in Peak

    def use(t0):
        for i in range(1201):
            st.add_sample(sample(t0 + i * 3, load=1000, grid=-1000, pv=0, ac_power=0))
    use(DAY0 + 21 * 3600)                                           # July 1: imports 1 kWh in Base
    aug = time.mktime((2026, 8, 3, 0, 0, 0, 0, 0, -1))
    use(aug + 18 * 3600)                                            # Aug 3: imports 1 kWh in Peak
    st.flush()
    imp = {"type": "tou", "rate": 0.20, "periods": [
        {"name": "Peak", "rate": 0.50, "days": "all", "start": "12:00", "end": "20:00"}]}
    an = Analytics(st, Tariff({"fixed_daily": 0.4, "import": imp,
                               "export": {"mode": "net_metering", "tou_match": True, "netting": "bank"}}))
    # one bill over both months: Peak export cancels Peak import, Base pays for itself
    b = an.bill("2026-07-01", "2026-08-31")
    rows = {r["name"]: r for r in b["rows"]}
    assert [r["name"] for r in b["rows"]] == ["Peak", "Base"]
    assert rows["Peak"]["import_kwh"] == pytest.approx(1, abs=0.02) and rows["Peak"]["export_kwh"] == pytest.approx(1, abs=0.02)
    assert rows["Peak"]["cost"] == pytest.approx(0, abs=0.01)
    assert rows["Base"]["net_kwh"] == pytest.approx(1, abs=0.02) and rows["Base"]["cost"] == pytest.approx(0.20, abs=0.01)
    assert b["fixed_cost"] == pytest.approx(62 * 0.4) and b["total_cost"] == pytest.approx(0.20 + 62 * 0.4, abs=0.01)
    # July alone: Peak export is banked, not used for Base
    jul = an.bill("2026-07-01", "2026-07-31")
    rows = {r["name"]: r for r in jul["rows"]}
    assert rows["Peak"]["banked_kwh"] == pytest.approx(1, abs=0.02) and rows["Peak"]["cost"] == 0
    assert jul["bank_out_kwh"]["Peak"] == pytest.approx(1, abs=0.02)
    # August alone: the Peak import is paid from July's bank
    b = an.bill("2026-08-01", "2026-08-31")
    peak = b["rows"][0]
    assert b["bank_in_kwh"]["Peak"] == pytest.approx(1, abs=0.02)
    assert peak["bank_used_kwh"] == pytest.approx(1, abs=0.02) and peak["cost"] == pytest.approx(0, abs=0.01)
    assert b["bank_out_kwh"] == {}
    st.close()
