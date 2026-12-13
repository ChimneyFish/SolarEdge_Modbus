"""Ready-made tariffs offered in Settings. Each one is a raw tariff that ``tariff.normalize`` accepts.

Rates change often: every preset carries its source and the date its numbers were taken, and the UI
shows both so they can be checked against the current bill.
"""
from __future__ import annotations

# LADWP R-1(B) residential time-of-use, 2026 "total consumption charge" per kWh (energy charge plus
# all adjustment factors), from https://webprod.ladwp.com/account/customer-service/electric-rates/residential-rates (read 2026-12-12).
#   High Peak: weekdays 13:00-17:00 · Low Peak: weekdays 10:00-13:00 and 17:00-20:00
#   Base: weekdays 20:00-10:00 and all weekend.  Service charge $12.00 / month.
# Columns: months, High Peak, Low Peak, Base.
_LADWP_R1B_2026 = [
    ([1, 2, 3], 0.27647, 0.27647, 0.25293),
    ([4, 5], 0.27238, 0.27238, 0.24884),
    ([6], 0.33078, 0.27238, 0.24494),
    ([7, 8, 9], 0.35124, 0.29284, 0.26540),
    ([10, 11, 12], 0.30168, 0.30168, 0.27814),
]


def _ladwp_r1b() -> dict:
    periods = []
    for months, high, low, base in _LADWP_R1B_2026:
        periods += [
            {"name": "High Peak", "rate": high, "days": "weekdays", "start": "13:00", "end": "17:00", "months": months},
            {"name": "Low Peak", "rate": low, "days": "weekdays", "start": "10:00", "end": "13:00", "months": months},
            {"name": "Low Peak", "rate": low, "days": "weekdays", "start": "17:00", "end": "20:00", "months": months},
            # everything else in these months (weekday nights, all weekend) is Base
            {"name": "Base", "rate": base, "days": "all", "start": "00:00", "end": "24:00", "months": months},
        ]
    return {
        "currency": "$",
        "fixed_daily": round(12.00 * 12 / 365, 4),  # $12.00 per month service charge
        "import": {"type": "tou", "rate": _LADWP_R1B_2026[-1][3], "periods": periods},
        # LADWP NEM: kWh netted 1:1 within each TOU period; excess is banked for that same period
        "export": {"mode": "net_metering", "tou_match": True, "netting": "bank", "surplus_rate": None},
    }


PRESETS = [
    {
        "id": "ladwp_r1b",
        "name": "LADWP R-1(B) Time of Use (2026 rates)",
        "summary": "High Peak weekdays 1–5 PM · Low Peak weekdays 10 AM–1 PM and 5–8 PM · Base nights and "
                   "weekends. Summer pricing June–September. $12/month service charge. Net metering: export "
                   "offsets import 1:1 only within the same TOU period; extra kWh are banked for that period.",
        "source": "https://webprod.ladwp.com/account/customer-service/electric-rates/residential-rates",
        "as_of": "2026-12-12",
        "tariff": _ladwp_r1b(),
    },
]
