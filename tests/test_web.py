import time

import pytest

from sedash.analytics import Analytics
from sedash.config import Config
from sedash.energy import BatteryEstimator, FlowConfig
from sedash.poller import Poller
from sedash.store import Store
from sedash.tariff import Tariff
from sedash.web import create_app

DAY0 = time.mktime((2026, 7, 1, 0, 0, 0, 0, 0, -1))


@pytest.fixture
def client(tmp_path):
    store = Store(tmp_path / "h.db")
    for i in range(1200):  # one hour at noon, 3 s polls, exporting 1 kW
        t = DAY0 + 12 * 3600 + i * 3
        store.add_sample({"t": t, "pv": 2000, "load": 1000, "grid": 1000, "ac_power": 2000,
                          "produced_wh": 2000 * i * 3 / 3600, "exported_wh": 1000 * i * 3 / 3600, "imported_wh": 0})
    store.flush()
    config = Config(tmp_path / "config.json")
    poller = Poller(None, 3.0, store, FlowConfig(), BatteryEstimator())
    app = create_app(poller, Analytics(store, Tariff()), config, read_only=False, write_token="tok")
    yield app.test_client(), config
    store.close()


def test_energy_and_series(client):
    c, _ = client
    d = c.get("/api/energy?start=2026-07-01&end=2026-07-31&group=day").get_json()
    assert [b["key"] for b in d["buckets"]] == ["2026-07-01"]
    assert d["total"]["solar_wh"] == pytest.approx(2000, abs=5)
    s = c.get("/api/series?day=2026-07-01").get_json()
    assert len(s["rows"]) == 12 and s["rows"][0]["pv"] == pytest.approx(2000)
    assert c.get("/api/energy?start=2026-07-31&end=2026-07-01").status_code == 400
    assert c.get("/api/energy?start=garbage&end=2026-07-01").status_code == 400


def test_site_requires_token_validates_and_prices(client):
    c, config = client
    body = {"system_kwp": 5, "tariff": {"import": {"rate": 0.3}, "export": {"mode": "net_billing", "rate": 0.1}}}
    assert c.post("/api/site", json=body).status_code == 401
    bad = c.post("/api/site", json={"tariff": {"import": {"rate": -2}}}, headers={"X-Write-Token": "tok"}).get_json()
    assert not bad["ok"] and "import rate" in bad["error"]
    ok = c.post("/api/site", json=body, headers={"X-Write-Token": "tok"}).get_json()
    assert ok["ok"] and config.get("system_kwp") == 5 and config.get("tariff")["export"]["rate"] == 0.1
    t = c.get("/api/energy?start=2026-07-01&end=2026-07-01").get_json()["total"]
    assert t["export_credit"] == pytest.approx(0.1, abs=0.002)
    assert t["specific_yield"] == pytest.approx(0.4, abs=0.01)


def test_csv_export(client):
    c, _ = client
    r = c.get("/api/export.csv?start=2026-07-01&end=2026-07-01&res=5m")
    lines = r.get_data(as_text=True).strip().splitlines()
    assert r.mimetype == "text/csv" and lines[0].startswith("time,solar_kwh") and len(lines) == 13
    day = c.get("/api/export.csv?start=2026-07-01&end=2026-07-01&res=day").get_data(as_text=True).splitlines()
    assert day[1].startswith("2026-07-01,1.99")


def test_data_without_inverter(client):
    c, _ = client
    d = c.get("/api/data").get_json()
    assert d["connected"] is False and "today" in d


def _other_app(tmp_path, name):
    store = Store(tmp_path / f"{name}.db")
    config = Config(tmp_path / f"{name}.json")
    poller = Poller(None, 3.0, store, FlowConfig(), BatteryEstimator())
    analytics = Analytics(store, Tariff())
    return create_app(poller, analytics, config, read_only=False, write_token=None).test_client(), store, config, poller


def test_backup_and_restore_on_another_machine(client, tmp_path):
    import io
    import zipfile
    c, config = client
    config.update(host="192.168.1.50", port=1502, unit=1, meter_roles={"123": "grid"}, system_kwp=7.6,
                  battery_capacity_wh=8330.0, battery_capacity_learned=True,
                  tariff={"currency": "$", "import": {"type": "flat", "rate": 0.3}})
    assert c.get("/api/backup").status_code == 401  # token required
    r = c.get("/api/backup", headers={"X-Write-Token": "tok"})
    assert r.status_code == 200 and r.mimetype == "application/zip"
    blob = r.data
    with zipfile.ZipFile(io.BytesIO(blob)) as z:
        assert {"history.db", "config.json", "manifest.json"} <= set(z.namelist())

    c2, store2, config2, poller2 = _other_app(tmp_path, "pi")
    up = lambda settings: c2.post("/api/backup/restore", data={  # noqa: E731
        "backup": (io.BytesIO(blob), "backup.zip"), "settings": settings}, content_type="multipart/form-data").get_json()
    j = up("1")
    assert j["ok"] and j["buckets"] == 12 and j["days"] == 1 and j["first_day"] == "2026-07-01"
    assert "meter roles" in j["settings"] and any("192.168.1.50" in s for s in j["settings"])
    d = c2.get("/api/energy?start=2026-07-01&end=2026-07-31&group=day").get_json()
    assert d["total"]["solar_wh"] == pytest.approx(2000, abs=5)
    assert config2.get("host") == "192.168.1.50" and poller2.se.host == "192.168.1.50"
    assert config2.get("meter_roles") == {"123": "grid"} and poller2.estimator.capacity_wh == 8330.0
    assert c2.get("/api/site").get_json()["tariff"]["import"]["rate"] == 0.3
    # restoring the same backup again changes nothing
    assert up("0")["buckets"] == 0
    assert c2.get("/api/energy?start=2026-07-01&end=2026-07-31&group=day").get_json()["total"]["solar_wh"] \
        == pytest.approx(2000, abs=5)
    store2.close()


def test_restore_keeps_fuller_local_buckets_and_rejects_junk(tmp_path):
    import io
    src = Store(tmp_path / "src.db")
    for i in range(100):  # 5 minutes of data in the first bucket only
        src.add_sample({"t": DAY0 + i * 3, "pv": 1000, "load": 500, "grid": 500, "ac_power": 1000,
                        "produced_wh": 1000 * i * 3 / 3600, "exported_wh": 500 * i * 3 / 3600, "imported_wh": 0})
    src.flush()
    src.backup_to(tmp_path / "copy.db")
    src.close()
    c2, store2, _, _ = _other_app(tmp_path, "pi")
    for i in range(200):  # the Pi already logged 10 minutes from the same start: its first bucket is as full
        store2.add_sample({"t": DAY0 + i * 3, "pv": 3000, "load": 500, "grid": 2500, "ac_power": 3000,
                           "produced_wh": 3000 * i * 3 / 3600, "exported_wh": 2500 * i * 3 / 3600, "imported_wh": 0})
    store2.flush()
    j = c2.post("/api/backup/restore", data={"backup": (open(tmp_path / "copy.db", "rb"), "copy.db")},
                content_type="multipart/form-data").get_json()
    assert j["ok"] and j["buckets"] == 0  # nothing the Pi has is replaced by a copy that covers no more time
    bad = c2.post("/api/backup/restore", data={"backup": (io.BytesIO(b"hello"), "x.zip")},
                  content_type="multipart/form-data").get_json()
    assert not bad["ok"] and "not a dashboard" in bad["error"]
    store2.close()
