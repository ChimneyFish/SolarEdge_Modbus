import datetime as dt
import time

import pytest

from sedash import portal_import as P
from sedash.analytics import Analytics
from sedash.store import BUCKET, Store
from sedash.tariff import Tariff

T0 = time.mktime((2026, 11, 3, 0, 0, 0, 0, 0, -1))  # local midnight


def stamp(t):
    return dt.datetime.fromtimestamp(t).astimezone().isoformat()


def meter_csv(dev, power, step=300, counter_start=1_000_000, start=T0):
    """A portal export for one meter: power[i] W averaged over the interval ending at reading i."""
    cols = ["Export Active Energy (Wh)", "Export Active Power Total (W)", "Import Active Power Total (W)",
            "Active Power Total (W)"]
    lines = ["Timestamp," + ",".join(f"{c} - {dev}" for c in cols)]
    cnt = counter_start
    for i, p in enumerate(power):
        if i:
            cnt += max(0, p) * step / 3600
        lines.append(f"{stamp(start + i * step)},{cnt:.0f},{max(0, p)},{max(0, -p)},{p}")
    return "\n".join(lines)


def test_scan_guesses_grid_and_production_from_the_night_load():
    grid = meter_csv("INV_00500", [-900] * 12 * 5 + [2000] * 12)      # night import, then export
    prod = meter_csv("INV_00101", [-20] * 12 * 5 + [4000] * 12)       # standby at night, then production
    devs = {d["device"]: d for d in P.scan([("g.csv", grid), ("p.csv", prod)])}
    assert devs["INV_00500"]["role"] == "grid" and devs["INV_00101"]["role"] == "production"
    assert devs["INV_00500"]["step_s"] == 300 and not devs["INV_00500"]["too_coarse"]


def test_daily_exports_are_rejected_for_tou():
    daily = meter_csv("INV_00500", [-900, -900, -900], step=86400)
    assert P.scan([("d.csv", daily)])[0]["too_coarse"]
    with pytest.raises(P.ImportError_):
        P.buckets([("d.csv", daily)], {"INV_00500": "grid"}, BUCKET)


def test_not_a_portal_export():
    with pytest.raises(P.ImportError_):
        P.parse("a,b\n1,2\n3,4\n")


def test_hourly_energy_is_spread_over_twelve_buckets():
    # 1 h import at 1200 W read at 01:00 covers 00:00-01:00
    grid = meter_csv("G", [0, -1200, 0], step=3600)
    parts = P.buckets([("g.csv", grid)], {"G": "grid"}, BUCKET)
    imp = {t: v["import_wh"] for (t, role), v in parts.items() if v.get("import_wh")}
    assert len(imp) == 12 and min(imp) == T0
    assert sum(imp.values()) == pytest.approx(1200)


def test_import_fills_history_and_never_touches_logged_buckets(tmp_path):
    st = Store(tmp_path / "h.db")
    # the dashboard logged 01:00-01:30 itself
    for i in range(600):
        st.add_sample({"t": T0 + 3600 + i * 3, "pv": 0, "load": 500, "grid": -500, "ac_power": 0})
    st.flush()
    logged_import = sum(r["import_wh"] for r in st.day_rows("2026-11-03"))
    n = 12 * 3  # 3 hours of 5-minute readings: 1 kWh/h import, solar from a separate upload
    grid = meter_csv("G", [-1000] * (n + 1))
    res = st.import_portal(P.buckets([("g.csv", grid)], {"G": "grid"}, BUCKET))
    # n + 1 readings: the first covers 23:55-00:00 of the day before; 01:00-01:30 stays as logged
    assert res["skipped"] == 6 and res["written"] == n + 1 - 6
    assert res["days"] == ["2026-11-02", "2026-11-03"]
    day = st.day_rows("2026-11-03")
    assert sum(r["import_wh"] for r in day) == pytest.approx(logged_import + (n - 6) * 1000 / 12, abs=1)
    assert all(r["home_wh"] == pytest.approx(r["import_wh"]) for r in day if r["t"] >= T0 + 7200)
    # solar arrives in a second upload: imported buckets are rebuilt with both, house use includes solar
    prod = meter_csv("P", [600] * (n + 1))
    st.import_portal(P.buckets([("p.csv", prod)], {"P": "production"}, BUCKET))
    r = next(x for x in st.day_rows("2026-11-03") if x["t"] == T0 + 7200)
    assert r["solar_wh"] == pytest.approx(50) and r["import_wh"] == pytest.approx(1000 / 12, abs=0.01)
    assert r["home_wh"] == pytest.approx(50 + 1000 / 12, abs=0.01)
    # importing the same file again changes nothing
    before = sum(x["import_wh"] for x in st.day_rows("2026-11-03"))
    st.import_portal(P.buckets([("g.csv", grid)], {"G": "grid"}, BUCKET))
    assert sum(x["import_wh"] for x in st.day_rows("2026-11-03")) == pytest.approx(before)
    assert st.portal_summary()["roles"] == ["grid", "production"]
    st.close()


def test_imported_days_feed_the_bill_check(tmp_path):
    st = Store(tmp_path / "h.db")
    power = [0] * (12 * 24 + 1)
    for i in range(1, len(power)):
        h = ((i - 1) * 300) // 3600                  # hour the interval falls in
        power[i] = 3000 if 13 <= h < 17 else -1000   # export 3 kW in the afternoon, import 1 kW otherwise
    st.import_portal(P.buckets([("g.csv", meter_csv("G", power))], {"G": "grid"}, BUCKET))
    imp = {"type": "tou", "rate": 0.25, "periods": [
        {"name": "High Peak", "rate": 0.35, "days": "all", "start": "13:00", "end": "17:00"}]}
    an = Analytics(st, Tariff({"import": imp, "export": {"mode": "net_metering", "tou_match": True}}))
    b = an.bill("2026-11-03", "2026-11-03")
    rows = {r["name"]: r for r in b["rows"]}
    assert rows["High Peak"]["export_kwh"] == pytest.approx(12, abs=0.01)
    assert rows["Base"]["import_kwh"] == pytest.approx(20, abs=0.01)
    assert b["total_cost"] == pytest.approx(20 * 0.25, abs=0.01)
    st.close()


def battery_csv(dev, charged, discharged, soe, step=300, start=T0):
    """Battery export as the portal writes it: per-interval energy deltas and state of energy."""
    lines = [f"Timestamp,Discharged Energy Delta (Wh) - {dev},Charged Energy Delta (Wh) - {dev},State Of Energy (%) - {dev}"]
    for i, (c, x, s) in enumerate(zip(charged, discharged, soe)):
        lines.append(f"{stamp(start + i * step)},{x},{c},{s}")
    return "\n".join(lines)


def test_battery_export_with_energy_deltas(tmp_path):
    n = 13
    bat = battery_csv("EH1530", [0] + [100] * 6 + [0] * 6, [0] * 7 + [50] * 6, [20] * n)
    dev = P.scan([("Battery.csv", bat)])[0]
    assert (dev["kind"], dev["role"]) == ("battery", "battery")
    grid = meter_csv("G", [-1000] * n)
    st = Store(tmp_path / "h.db")
    st.import_portal(P.buckets([("g.csv", grid), ("Battery.csv", bat)], {"G": "grid", "EH1530": "battery"}, BUCKET))
    day = st.day_rows("2026-11-03")
    assert sum(r["charge_wh"] for r in day) == pytest.approx(600) and sum(r["discharge_wh"] for r in day) == pytest.approx(300)
    # no production meter here: house use is the grid import, whatever the battery does (DC-coupled)
    first = next(r for r in day if r["t"] == T0)
    assert first["home_wh"] == pytest.approx(1000 / 12, abs=0.01) and first["battery"] == pytest.approx(1200)
    assert first["soe"] == 20
    st.close()


def test_dc_coupled_battery_is_inside_the_production_meter(tmp_path):
    # evening: the inverter puts out 450 Wh/5 min, all of it from the battery (500 Wh discharged, DC side)
    st = Store(tmp_path / "h.db")
    prod = meter_csv("P", [5400] * 3)
    grid = meter_csv("G", [-1200] * 3)
    bat = battery_csv("B", [0] * 3, [500] * 3, [50] * 3)
    st.import_portal(P.buckets([("p", prod), ("g", grid), ("b", bat)], {"P": "production", "G": "grid", "B": "battery"}, BUCKET))
    r = next(x for x in st.day_rows("2026-11-03") if x["t"] == T0)
    assert r["inverter_wh"] == pytest.approx(450)
    assert r["home_wh"] == pytest.approx(450 + 100)         # inverter output + grid import, battery not counted twice
    assert r["solar_wh"] == 0                               # the panels made nothing: output was the battery
    st.close()
