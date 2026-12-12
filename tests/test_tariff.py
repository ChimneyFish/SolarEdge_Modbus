import time

import pytest

from sedash.tariff import Tariff, normalize


def epoch(y, mo, d, h, mi=0):
    return time.mktime((y, mo, d, h, mi, 0, 0, 0, -1))


TOU = {"currency": "$", "import": {"type": "tou", "rate": 0.20, "periods": [
    {"name": "Peak", "rate": 0.50, "days": "weekdays", "start": "16:00", "end": "21:00", "months": [6, 7, 8, 9]},
    {"name": "Super off-peak", "rate": 0.10, "days": "all", "start": "23:00", "end": "06:00"},
]}}


def test_flat_net_metering_credits_retail():
    t = Tariff({"import": {"type": "flat", "rate": 0.3}})
    irate, iname, erate, _ = t.at(epoch(2026, 7, 1, 12))
    assert (irate, iname, erate) == (0.3, "Flat", 0.3)
    assert t.configured


def test_tou_periods_seasons_and_weekdays():
    t = Tariff(TOU)
    assert t.at(epoch(2026, 7, 1, 17))[:2] == (0.50, "Peak")      # Wednesday in July
    assert t.at(epoch(2026, 7, 4, 17))[:2] == (0.20, "Base")      # Saturday
    assert t.at(epoch(2026, 12, 2, 17))[:2] == (0.20, "Base")     # December: peak is summer only
    assert t.at(epoch(2026, 12, 2, 23, 30))[:2] == (0.10, "Super off-peak")
    assert t.at(epoch(2026, 12, 3, 5, 55))[:2] == (0.10, "Super off-peak")  # after midnight
    assert t.at(epoch(2026, 12, 3, 6, 0))[:2] == (0.20, "Base")


def test_midnight_crossing_uses_previous_days_weekday_set():
    t = Tariff({"import": {"type": "tou", "rate": 0.2, "periods": [
        {"name": "Fri night", "rate": 0.05, "days": "weekdays", "start": "22:00", "end": "02:00"}]}})
    assert t.at(epoch(2026, 12, 5, 1))[1] == "Fri night"   # Saturday 01:00 belongs to Friday night
    assert t.at(epoch(2026, 12, 7, 1))[1] == "Base"        # Monday 01:00 belongs to Sunday night


def test_net_billing_tou_export_and_none():
    t = Tariff({"import": {"type": "flat", "rate": 0.3}, "export": {"mode": "net_billing", "type": "tou", "rate": 0.04,
                "periods": [{"name": "Evening", "rate": 0.25, "days": "all", "start": "17:00", "end": "20:00"}]}})
    assert t.at(epoch(2026, 7, 1, 12))[2:] == (0.04, "Base")
    assert t.at(epoch(2026, 7, 1, 18))[2:] == (0.25, "Evening")
    assert Tariff({"import": {"rate": 0.3}, "export": {"mode": "none"}}).at(epoch(2026, 7, 1, 12))[2] == 0.0


def test_surplus_adjustment():
    t = Tariff({"import": {"rate": 0.3}, "export": {"mode": "net_metering", "surplus_rate": 0.05}})
    # exported 300 kWh, imported 100 kWh, credited at 0.30 -> 200 kWh excess re-valued at 0.05
    assert t.surplus_adjustment(100_000, 300_000, 90.0) == pytest.approx(200 * 0.25)
    assert t.surplus_adjustment(300_000, 100_000, 30.0) == 0.0
    assert Tariff({"import": {"rate": 0.3}}).surplus_adjustment(0, 100_000, 30.0) == 0.0  # no surplus rate set


def _agg(tou):
    return {"import_wh": sum(p.get("import_wh", 0) for p in tou.values()),
            "export_wh": sum(p.get("export_wh", 0) for p in tou.values()),
            "export_credit": sum(p.get("export_credit", 0) for p in tou.values()), "tou": tou}


def test_tou_match_nets_each_rate_period_on_its_own():
    raw = {"import": TOU["import"], "export": {"mode": "net_metering", "tou_match": True}}
    t = Tariff(raw)
    assert t.cfg["export"]["tou_match"] is True
    tou = {  # Peak: export 10 kWh, import 4 -> 6 kWh unmatched; Base: export 2, import 5 -> fully matched
        "Peak": {"import_wh": 4000, "export_wh": 10_000, "export_credit": 5.0},
        "Base": {"import_wh": 5000, "export_wh": 2000, "export_credit": 0.4},
        "Super off-peak": {"import_wh": 3000},
    }
    total, per = t.true_up(_agg(tou))
    assert per == {"Peak": pytest.approx(6 * 0.50)}             # no surplus rate: unmatched kWh earn nothing
    assert total == pytest.approx(3.0)
    # the overall totals (12 kWh export vs 12 kWh import) would net to zero without per-period matching
    assert Tariff({**raw, "export": {"mode": "net_metering"}}).true_up(_agg(tou)) == (0.0, {})
    # with a surplus rate the unmatched Peak kWh earn it instead of nothing
    total, _ = Tariff({**raw, "export": {"mode": "net_metering", "tou_match": True, "surplus_rate": 0.05}}).true_up(_agg(tou))
    assert total == pytest.approx(6 * 0.45)


def test_tou_match_only_applies_to_net_metering():
    assert Tariff({"export": {"mode": "net_billing", "rate": 0.05, "tou_match": True}}).cfg["export"]["tou_match"] is False
    assert Tariff({"export": {"mode": "net_metering"}}).cfg["export"]["tou_match"] is False


@pytest.mark.parametrize("bad", [
    {"import": {"rate": -1}},
    {"import": {"rate": "abc"}},
    {"import": {"type": "tou", "periods": [{"rate": 0.1, "start": "25:00", "end": "01:00"}]}},
    {"import": {"type": "tou", "periods": [{"rate": 0.1, "start": "10:00", "end": "10:00"}]}},
    {"import": {"type": "tou", "periods": [{"rate": 0.1, "start": "10:00", "end": "11:00", "months": [13]}]}},
    {"export": {"mode": "feed_in"}},
])
def test_validation(bad):
    with pytest.raises(ValueError):
        normalize(bad)


def test_unconfigured_default():
    assert not Tariff().configured
