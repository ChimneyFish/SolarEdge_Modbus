"""Electricity tariff: what imported energy costs and what exported energy earns.

Import pricing is a flat rate, or a time-of-use (TOU) schedule: a base rate plus named periods
(e.g. "Peak 16:00-21:00 weekdays, Jun-Sep"). The first matching period wins; no match = base rate.

Export compensation (``export.mode``):
  * ``net_metering`` - 1:1 retail credit: each exported kWh is worth the import rate in effect at
    that moment (TOU-aware). Optionally, export beyond what was imported over the netting period
    (``monthly`` or ``annual``) is paid at ``surplus_rate`` instead (a "true-up"/net surplus rate).
    With ``tou_match`` set, netting is 1:1 in kWh *within each rate period*: a kWh exported during
    Peak cancels only a kWh imported during Peak (likewise Off-peak, Base, ...). Export beyond the
    same period's import cannot offset other periods; it earns ``surplus_rate``, or nothing.
    ``netting = "bank"`` bills monthly and carries excess export forward as banked kWh instead
    (LADWP-style): a month's export first offsets that month's import, the rest goes into the bank
    and offsets import in later months only. With ``tou_match`` there is one bank per rate period
    (banked Peak kWh offset only Peak import); otherwise one bank for all. Banked kWh never expire
    and earn nothing; ``surplus_rate`` is not used.
  * ``net_billing``  - exports earn a separate export rate, flat or with its own TOU periods
    (avoided-cost / NEM 3.0 / feed-in tariff style).
  * ``none``         - exports earn nothing.

``fixed_daily`` is a connection charge per day: it is part of the bill but not of the savings.
"""
from __future__ import annotations

import copy
import hashlib
import json
import re
import time

DAY_SETS = {"all": set(range(7)), "weekdays": {0, 1, 2, 3, 4}, "weekends": {5, 6}}
EXPORT_MODES = ("net_metering", "net_billing", "none")
NETTING = ("monthly", "annual", "bank")
SLOT = 5  # minutes - rates are resolved per 5-minute slot, the resolution of the energy rollups
TIME_RE = re.compile(r"^([01]?\d|2[0-4]):([0-5]\d)$")
MAX_RATE = 100.0  # per kWh - generous ceiling that still catches "45" typed for "0.45" in cents-free currencies

DEFAULT = {
    "currency": "$",
    "fixed_daily": 0.0,
    "import": {"type": "flat", "rate": 0.0, "periods": []},
    "export": {"mode": "net_metering", "type": "flat", "rate": 0.0, "periods": [],
               "surplus_rate": None, "netting": "monthly", "tou_match": False},
}


def _minutes(s: str, what: str) -> int:
    m = TIME_RE.match(str(s).strip())
    if not m:
        raise ValueError(f"{what}: time must be HH:MM, got {s!r}")
    v = int(m.group(1)) * 60 + int(m.group(2))
    if v > 1440:
        raise ValueError(f"{what}: time must be 00:00-24:00")
    return v


def _rate(v, what: str, allow_none=False):
    if v in (None, "") and allow_none:
        return None
    try:
        r = float(v)
    except (TypeError, ValueError):
        raise ValueError(f"{what} must be a number") from None
    if not 0 <= r <= MAX_RATE:
        raise ValueError(f"{what} must be between 0 and {MAX_RATE:g} per kWh")
    return r


def _periods(raw, what: str) -> list[dict]:
    if not isinstance(raw, list):
        raise ValueError(f"{what}: periods must be a list")
    out = []
    for i, p in enumerate(raw, 1):
        if not isinstance(p, dict):
            raise ValueError(f"{what} period {i}: must be an object")
        name = str(p.get("name") or f"Period {i}").strip()[:40]
        label = f"{what} period “{name}”"
        days = p.get("days", "all")
        if days not in DAY_SETS:
            raise ValueError(f"{label}: days must be one of {', '.join(DAY_SETS)}")
        start, end = _minutes(p.get("start", ""), label), _minutes(p.get("end", ""), label)
        if start == end:
            raise ValueError(f"{label}: start and end are the same time")
        months = p.get("months") or []
        if not isinstance(months, list) or any(not isinstance(m, int) or not 1 <= m <= 12 for m in months):
            raise ValueError(f"{label}: months must be numbers 1-12 (empty = all year)")
        out.append({"name": name, "rate": _rate(p.get("rate"), f"{label} rate"), "days": days,
                    "start": f"{start // 60:02d}:{start % 60:02d}", "end": f"{end // 60:02d}:{end % 60:02d}",
                    "months": sorted(set(months))})
    return out


def normalize(raw: dict | None) -> dict:
    """Validate a tariff from the UI/config and fill defaults. Raises ValueError with a readable message."""
    raw = raw or {}
    t = copy.deepcopy(DEFAULT)
    t["currency"] = str(raw.get("currency", t["currency"]) or "$").strip()[:4]
    fixed = raw.get("fixed_daily", 0) or 0
    try:
        t["fixed_daily"] = float(fixed)
    except (TypeError, ValueError):
        raise ValueError("fixed daily charge must be a number") from None
    if not 0 <= t["fixed_daily"] <= 1000:
        raise ValueError("fixed daily charge must be 0-1000")

    imp = raw.get("import") or {}
    t["import"]["type"] = "tou" if imp.get("type") == "tou" else "flat"
    t["import"]["rate"] = _rate(imp.get("rate", 0) or 0, "import rate")
    t["import"]["periods"] = _periods(imp.get("periods") or [], "import") if t["import"]["type"] == "tou" else []

    exp = raw.get("export") or {}
    mode = exp.get("mode", "net_metering")
    if mode not in EXPORT_MODES:
        raise ValueError(f"export mode must be one of {', '.join(EXPORT_MODES)}")
    e = t["export"]
    e["mode"] = mode
    e["type"] = "tou" if exp.get("type") == "tou" and mode == "net_billing" else "flat"
    e["rate"] = _rate(exp.get("rate", 0) or 0, "export rate") if mode == "net_billing" else 0.0
    e["periods"] = _periods(exp.get("periods") or [], "export") if e["type"] == "tou" else []
    e["surplus_rate"] = _rate(exp.get("surplus_rate"), "net surplus rate", allow_none=True) if mode == "net_metering" else None
    e["tou_match"] = mode == "net_metering" and exp.get("tou_match") in (True, 1, "true", "1", "on")
    e["netting"] = exp.get("netting", "monthly") if exp.get("netting", "monthly") in NETTING else "monthly"
    return t


def _match(p, month, wd, minute) -> bool:
    if p["months"] and month not in p["months"]:
        return False
    s, e = _minutes(p["start"], ""), _minutes(p["end"], "")
    if s < e:
        return wd in DAY_SETS[p["days"]] and s <= minute < e
    # crosses midnight: the part after midnight belongs to the next calendar day's weekday set
    if minute >= s:
        return wd in DAY_SETS[p["days"]]
    return minute < e and (wd - 1) % 7 in DAY_SETS[p["days"]]


class Tariff:
    def __init__(self, raw: dict | None = None):
        self.cfg = normalize(raw)
        self.rev = hashlib.sha1(json.dumps(self.cfg, sort_keys=True).encode()).hexdigest()[:12]
        self._tables: dict = {}

    @property
    def currency(self):
        return self.cfg["currency"]

    @property
    def configured(self) -> bool:
        i, e = self.cfg["import"], self.cfg["export"]
        return bool(i["rate"] or any(p["rate"] for p in i["periods"]) or e["rate"] or self.cfg["fixed_daily"])

    @property
    def export_mode(self):
        return self.cfg["export"]["mode"]

    def _table(self, month, wd):
        """Per-5-minute-slot (import rate, import period, export rate, export period) for one month/weekday."""
        key = (month, wd)
        tab = self._tables.get(key)
        if tab is not None:
            return tab
        imp, exp = self.cfg["import"], self.cfg["export"]
        tab = []
        for slot in range(1440 // SLOT):
            minute = slot * SLOT
            ip = next((p for p in imp["periods"] if _match(p, month, wd, minute)), None)
            irate, iname = (ip["rate"], ip["name"]) if ip else (imp["rate"], "Base" if imp["periods"] else "Flat")
            if exp["mode"] == "net_metering":
                erate, ename = irate, iname
            elif exp["mode"] == "net_billing":
                ep = next((p for p in exp["periods"] if _match(p, month, wd, minute)), None)
                erate, ename = (ep["rate"], ep["name"]) if ep else (exp["rate"], "Base" if exp["periods"] else "Flat")
            else:
                erate, ename = 0.0, "No credit"
            tab.append((irate, iname, erate, ename))
        self._tables[key] = tab
        return tab

    def at(self, t: float):
        """(import rate, import period name, export rate, export period name) at epoch t, local time."""
        lt = time.localtime(t)
        return self._table(lt.tm_mon, lt.tm_wday)[(lt.tm_hour * 60 + lt.tm_min) // SLOT]

    def period_names(self) -> list[str]:
        """Import rate periods that occur at some hour of the year, dearest first."""
        rates: dict = {}
        for month in range(1, 13):
            for wd in range(7):
                for rate, name, _, _ in self._table(month, wd):
                    rates[name] = max(rates.get(name, 0.0), rate)
        return sorted(rates, key=lambda n: (-rates[n], n))

    def describe_now(self, t: float | None = None) -> dict:
        irate, iname, erate, ename = self.at(t or time.time())
        return {"import_rate": irate, "import_period": iname, "export_rate": erate, "export_period": ename,
                "tou": bool(self.cfg["import"]["periods"]), "currency": self.currency}

    def unpriced(self) -> list[dict]:
        """Hours no rate period covers while the base rate is 0: they would be billed at nothing.

        [{"day": 0 = Monday, "start": "HH:MM", "end": "HH:MM", "months": [..]}]. A period entered with a
        rate of 0 (free nights) is deliberate and not listed."""
        imp = self.cfg["import"]
        if not imp["periods"] or imp["rate"]:
            return []
        gaps: dict = {}
        for month in range(1, 13):
            for wd in range(7):
                start = None
                for minute in range(0, 1441, SLOT):
                    bare = minute < 1440 and not any(_match(p, month, wd, minute) for p in imp["periods"])
                    if bare and start is None:
                        start = minute
                    elif not bare and start is not None:
                        gaps.setdefault((wd, start, minute), []).append(month)
                        start = None
        hm = lambda m: f"{m // 60:02d}:{m % 60:02d}"  # noqa: E731
        return [{"day": wd, "start": hm(a), "end": hm(b), "months": months}
                for (wd, a, b), months in sorted(gaps.items())]

    @staticmethod
    def _excess(import_wh: float, export_wh: float, export_credit: float, surplus_rate: float) -> float:
        """Credit to take back when export exceeds import: the excess is re-valued at surplus_rate."""
        if export_wh <= import_wh or export_wh <= 0:
            return 0.0
        excess_kwh = (export_wh - import_wh) / 1000
        avg_credit = export_credit / (export_wh / 1000)
        return max(0.0, excess_kwh * (avg_credit - surplus_rate))

    def surplus_adjustment(self, import_wh: float, export_wh: float, export_credit: float) -> float:
        """Credit to take back for one netting period: export beyond import earns the surplus rate, not retail."""
        e = self.cfg["export"]
        if e["mode"] != "net_metering" or e["surplus_rate"] is None:
            return 0.0
        return self._excess(import_wh, export_wh, export_credit, e["surplus_rate"])

    def true_up(self, agg: dict) -> tuple[float, dict]:
        """Net-metering adjustment for one netting period, from its combined aggregate (with ``tou``).

        Returns (total, {rate period name: adjustment}). Without ``tou_match`` it is the plain
        surplus true-up over all energy. With it, each rate period is netted on its own, kWh for kWh:
        export up to that period's import keeps its retail credit; the rest earns the surplus rate (or 0).
        """
        e = self.cfg["export"]
        if e["mode"] != "net_metering":
            return 0.0, {}
        if not e["tou_match"]:
            return self.surplus_adjustment(agg["import_wh"], agg["export_wh"], agg["export_credit"]), {}
        surplus = e["surplus_rate"] or 0.0
        per = {}
        for name, p in (agg.get("tou") or {}).items():
            a = self._excess(p.get("import_wh", 0.0), p.get("export_wh", 0.0), p.get("export_credit", 0.0), surplus)
            if a:
                per[name] = a
        return sum(per.values()), per

    def bank_step(self, agg: dict, bank: dict) -> tuple[float, dict, dict]:
        """One billing month with banked kWh (``netting = "bank"``).

        ``bank`` maps pool -> banked Wh carried in (pool = rate period name with ``tou_match``, else
        "All"). Returns (adjustment, {pool: adjustment}, new bank). The adjustment is added to the
        month's import cost minus export credit: it takes back the credit of export that went into
        the bank and gives credit, at the month's average import rate, for banked kWh used.
        """
        if self.cfg["export"]["mode"] != "net_metering":
            return 0.0, {}, dict(bank)
        if self.cfg["export"]["tou_match"]:
            pools = agg.get("tou") or {}
        else:
            pools = {"All": {k: agg.get(k, 0.0) for k in ("import_wh", "import_cost", "export_wh", "export_credit")}}
        new, per = dict(bank), {}
        for name in set(pools) | set(bank):
            p = pools.get(name, {})
            imp, exp = p.get("import_wh", 0.0), p.get("export_wh", 0.0)
            a = 0.0
            if exp > imp:                                   # leftover export goes into the bank
                a += (exp - imp) / exp * p.get("export_credit", 0.0)
                new[name] = new.get(name, 0.0) + exp - imp
            elif imp > exp and new.get(name, 0.0) > 0:      # import not covered this month: draw on the bank
                used = min(imp - exp, new[name])
                a -= used / imp * p.get("import_cost", 0.0)
                new[name] -= used
            if a:
                per[name] = a
        return sum(per.values()), per, {k: v for k, v in new.items() if v > 0.01}
