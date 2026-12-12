"""Energy, cost and performance figures for days, months, years and arbitrary ranges.

Everything is summed from the 5-minute rollups. A past day's aggregate is cached until its rollups
change or the tariff changes; today is always recomputed.
"""
from __future__ import annotations

import datetime as dt
import time

from .store import BUCKET, ENERGY_FIELDS, Store
from .tariff import Tariff

COST_FIELDS = ["import_cost", "export_credit", "baseline_cost"]
SUM_FIELDS = ENERGY_FIELDS + COST_FIELDS + ["secs", "fill_secs", "metered_secs", "ac_wh", "dc_wh"]
MAX_FIELDS = {"pv_peak_w": "pv_max", "load_peak_w": "load_max", "import_peak_w": None, "soe_max": "soe_max",
              "temp_max": "temp_max", "ac_voltage_max": "ac_voltage_max", "grid_voltage_max": "grid_voltage_max"}
MIN_FIELDS = {"soe_min": "soe_min", "ac_voltage_min": "ac_voltage_min", "grid_voltage_min": "grid_voltage_min"}


def _date(s: str) -> dt.date:
    return dt.date.fromisoformat(s)


def day_aggregate(rows: list[dict], tariff: Tariff) -> dict:
    """Sum one day's rollups, pricing every 5-minute bucket at the rate in effect at its midpoint."""
    a = dict.fromkeys(SUM_FIELDS, 0.0)
    a["tou"] = {}
    for r in rows:
        irate, iname, erate, ename = tariff.at(r["t"] + BUCKET / 2)
        imp, exp, home = r["import_wh"] or 0, r["export_wh"] or 0, r["home_wh"] or 0
        for k in ENERGY_FIELDS:
            a[k] += r[k] or 0
        a["import_cost"] += imp / 1000 * irate
        a["export_credit"] += exp / 1000 * erate
        a["baseline_cost"] += home / 1000 * irate  # what the house would have paid with no solar or battery
        a["secs"] += r["secs"]
        a["fill_secs"] += r["fill_secs"]
        a["metered_secs"] += r["metered_secs"]
        if r["ac_power"] is not None and r["dc_power"] is not None and r["dc_power"] > 50:  # inverter efficiency
            a["ac_wh"] += r["ac_power"] * r["secs"] / 3600
            a["dc_wh"] += r["dc_power"] * r["secs"] / 3600
        p = a["tou"].setdefault(iname, {"import_wh": 0.0, "import_cost": 0.0, "home_wh": 0.0})
        p["rate"] = irate
        p["import_wh"] += imp
        p["import_cost"] += imp / 1000 * irate
        p["home_wh"] += home
        if exp:
            q = a["tou"].setdefault(ename, {"import_wh": 0.0, "import_cost": 0.0, "home_wh": 0.0})
            q["export_rate"] = erate
            q["export_wh"] = q.get("export_wh", 0.0) + exp
            q["export_credit"] = q.get("export_credit", 0.0) + exp / 1000 * erate
        for out, col in MAX_FIELDS.items():
            v = (-r["grid_min"] if r.get("grid_min") is not None and r["grid_min"] < 0 else None) \
                if out == "import_peak_w" else r.get(col)
            if v is not None:
                a[out] = max(a.get(out, v), v)
        for out, col in MIN_FIELDS.items():
            v = r.get(col)
            if v is not None:
                a[out] = min(a.get(out, v), v)
    a["buckets"] = len(rows)
    return a


def combine(aggs: list[dict]) -> dict:
    out = dict.fromkeys(SUM_FIELDS, 0.0)
    out["tou"], out["buckets"] = {}, 0
    for a in aggs:
        for k in SUM_FIELDS:
            out[k] += a.get(k, 0.0)
        out["buckets"] += a.get("buckets", 0)
        for k in MAX_FIELDS:
            if a.get(k) is not None:
                out[k] = max(out.get(k, a[k]), a[k])
        for k in MIN_FIELDS:
            if a.get(k) is not None:
                out[k] = min(out.get(k, a[k]), a[k])
        for name, p in a.get("tou", {}).items():
            q = out["tou"].setdefault(name, {})
            for k, v in p.items():
                q[k] = v if k in ("rate", "export_rate") else q.get(k, 0.0) + v
    return out


def finalize(a: dict, tariff: Tariff, kwp: float | None, days: int, hours: float, adj: float = 0.0) -> dict:
    """Add the derived figures: ratios, bill, savings, specific yield. ``adj`` = net-surplus true-up."""
    solar, home, imp, exp = a["solar_wh"], a["home_wh"], a["import_wh"], a["export_wh"]
    net_energy_cost = a["import_cost"] - a["export_credit"] + adj
    covered = a["secs"] + a["fill_secs"]
    out = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in a.items() if k != "tou"}
    out.update({
        "days": days, "hours": round(hours, 2),
        "self_sufficiency_pct": round(100 * max(0.0, min(1.0, 1 - imp / home)), 1) if home > 0 else None,
        "self_consumption_pct": round(100 * max(0.0, min(1.0, (solar - exp) / solar)), 1) if solar > 0 else None,
        "net_grid_wh": round(imp - exp, 1),
        "surplus_adjustment": round(adj, 4),
        "fixed_cost": round(tariff.cfg["fixed_daily"] * days, 4),
        "bill": round(net_energy_cost + tariff.cfg["fixed_daily"] * days, 4),
        "savings": round(a["baseline_cost"] - net_energy_cost, 4),
        "coverage_pct": round(min(100.0, 100 * covered / (hours * 3600)), 1) if hours > 0 else None,
        "filled_pct": round(100 * a["fill_secs"] / covered, 1) if covered else 0.0,
        "metered_pct": round(100 * a["metered_secs"] / covered, 1) if covered else 0.0,
        "inverter_efficiency_pct": round(100 * a["ac_wh"] / a["dc_wh"], 1) if a["dc_wh"] > 100 else None,
        "specific_yield": round(solar / 1000 / kwp, 3) if kwp else None,             # kWh per kWp
        "capacity_factor_pct": round(100 * solar / 1000 / (kwp * hours), 2) if kwp and hours else None,
    })
    if a.get("tou"):
        out["tou"] = [{"name": n, **{k: round(v, 4) for k, v in p.items()}} for n, p in
                      sorted(a["tou"].items(), key=lambda kv: (-kv[1].get("rate", -1), kv[0]))]
    return out


class Analytics:
    def __init__(self, store: Store, tariff: Tariff, kwp: float | None = None):
        self.store, self.tariff, self.kwp = store, tariff, kwp
        self._cache: dict = {}

    # ---- days
    def day(self, day: str) -> dict | None:
        """Raw (not finalized) aggregate for one local calendar day, or None if nothing was logged."""
        today = dt.date.today().isoformat()
        key = (self.store.rev.get(day, 0), self.tariff.rev)
        if day != today:
            hit = self._cache.get(day)
            if hit and hit[0] == key:
                return hit[1]
        rows = self.store.day_rows(day)
        agg = day_aggregate(rows, self.tariff) if rows else None
        if day < today:
            self._cache[day] = (key, agg)
        return agg

    @staticmethod
    def _day_hours(day: str) -> float:
        d = _date(day)
        today = dt.date.today()
        if d < today:
            start = time.mktime(d.timetuple())
            return (time.mktime((d + dt.timedelta(days=1)).timetuple()) - start) / 3600  # 23/25 h on DST days
        if d == today:
            return (time.time() - time.mktime(today.timetuple())) / 3600
        return 0.0

    def today(self) -> dict:
        day = dt.date.today().isoformat()
        a = self.day(day)
        if a is None:
            return {}
        out = finalize(a, self.tariff, self.kwp, 1, self._day_hours(day))
        rows = self.store.day_rows(day)
        first = next((r for r in rows if r["n"]), None)
        out["since"] = first["t"] if first else None
        return out

    # ---- ranges
    def energy(self, start: str, end: str, group: str = "day") -> dict:
        """Totals per day / month / year for local dates start..end (inclusive), plus the range total."""
        d0, d1 = _date(start), min(_date(end), dt.date.today())
        if group not in ("day", "month", "year"):
            raise ValueError("group must be day, month or year")
        gkey = {"day": lambda d: d, "month": lambda d: d[:7], "year": lambda d: d[:4]}[group]
        netting = self.tariff.cfg["export"]["netting"]
        nkey = (lambda d: d[:7]) if netting == "monthly" else (lambda d: d[:4])

        groups: dict = {}   # group key -> [(day, agg)]
        nets: dict = {}     # netting period -> [agg]
        d = d0
        while d <= d1:
            iso = d.isoformat()
            a = self.day(iso)
            if a is not None:
                groups.setdefault(gkey(iso), []).append((iso, a))
                nets.setdefault(nkey(iso), []).append(a)
            d += dt.timedelta(days=1)

        # net-metering true-up per netting period (overall, or per rate period with tou_match);
        # booked on the bucket that contains the whole period
        adj, adj_tou = {}, {}
        for k, aggs in nets.items():
            adj[k], per = self.tariff.true_up(combine(aggs))
            for name, v in per.items():
                adj_tou[name] = adj_tou.get(name, 0.0) + v
        coarse = (group == "year") or (group == "month" and netting == "monthly")

        buckets = []
        for k, items in groups.items():
            c = combine([a for _, a in items])
            hours = sum(self._day_hours(day) for day, _ in items)
            # coarse groups contain whole netting periods: month bucket <- that month, year <- its months/year
            b_adj = sum(v for nk, v in adj.items() if nk[:len(k)] == k) if coarse else 0.0
            b = finalize(c, self.tariff, self.kwp, len(items), hours, b_adj)
            if group != "day":
                b.pop("tou", None)
            b["key"] = k
            b["partial"] = items[-1][0] == dt.date.today().isoformat()
            buckets.append(b)

        alldays = [a for items in groups.values() for _, a in items]
        total = finalize(combine(alldays), self.tariff, self.kwp, len(alldays),
                         sum(self._day_hours(day) for items in groups.values() for day, _ in items),
                         sum(adj.values())) if alldays else None
        if total:
            for p in total.get("tou", []):
                if p["name"] in adj_tou:
                    p["true_up"] = round(adj_tou[p["name"]], 4)
            best = max(((day, a) for items in groups.values() for day, a in items), key=lambda x: x[1]["solar_wh"])
            total["best_day"] = {"day": best[0], "solar_wh": round(best[1]["solar_wh"], 1)}
        return {"start": d0.isoformat(), "end": _date(end).isoformat(), "group": group, "buckets": buckets,
                "total": total, "currency": self.tariff.currency, "tariff_configured": self.tariff.configured,
                "export_mode": self.tariff.export_mode, "netting": netting,
                "tou_match": self.tariff.cfg["export"]["tou_match"], "kwp": self.kwp,
                "first_day": self.store.first_day(), "today": dt.date.today().isoformat()}

    def series(self, start: float, end: float, points: int = 600) -> list[dict]:
        """Rollups between two epochs, averaged down to at most ``points`` time bins."""
        rows = self.store.rows(start, end)
        out = []
        for r in rows:
            o = {k: v for k, v in r.items() if k not in ("day",)}
            o["t"] = r["t"] + BUCKET / 2
            out.append(o)
        return downsample(out, points, start)


def downsample(rows: list[dict], max_points: int, start: float | None = None) -> list[dict]:
    """Average rows into at most max_points equal-width time bins (empty bins dropped, so gaps stay gaps).
    Energy fields (``*_wh``) are summed, ``*_max``/``*_min`` keep the extreme, everything else is averaged."""
    if len(rows) <= max_points:
        return rows
    t0 = rows[0]["t"] if start is None else min(start, rows[0]["t"])
    width = max((rows[-1]["t"] - t0) / max_points, 1e-9)
    bins: dict = {}
    for r in rows:
        bins.setdefault(min(int((r["t"] - t0) / width), max_points - 1), []).append(r)
    out = []
    keys = [k for k in rows[0] if k != "t"]
    for _, chunk in sorted(bins.items()):
        rec = {"t": sum(c["t"] for c in chunk) / len(chunk)}
        for k in keys:
            vals = [c[k] for c in chunk if isinstance(c.get(k), (int, float))]
            if not vals:
                rec[k] = None
            elif k.endswith("_wh") or k in ("secs", "fill_secs", "metered_secs", "n"):
                rec[k] = sum(vals)
            elif k.endswith("_max"):
                rec[k] = max(vals)
            elif k.endswith("_min"):
                rec[k] = min(vals)
            else:
                rec[k] = sum(vals) / len(vals)
        out.append(rec)
    return out
