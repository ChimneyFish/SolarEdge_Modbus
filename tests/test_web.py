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
