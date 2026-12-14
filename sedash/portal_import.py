"""Import history exported from the SolarEdge monitoring portal ("Analysis" -> export CSV).

Each export has a ``Timestamp`` column (ISO 8601 with UTC offset) and one column per measurement,
named ``"<measurement> (<unit>) - <device>"``. A device is the inverter (``7402A601``) or one of its
meters or batteries (``7402A601_00101``, ``7402A601_00500``, ...). Which meter is which is not in
the file, so ``scan`` guesses a role from the data and the user can correct it before ``apply``.

Readings are taken at the end of their interval: a 5-minute power average stamped 12:05 covers
12:00-12:05 (checked against the meters' energy counters). Energy comes from a lifetime counter when
the export has one, from the average power otherwise. Hourly exports are spread evenly over the
hour's twelve 5-minute buckets; TOU periods change on the hour, so period totals stay exact.
"""
from __future__ import annotations

import csv
import datetime as dt
import io
import re
import statistics
from collections import defaultdict

COL_RE = re.compile(r"^(.*?)\s*\(([^)]*)\)\s*-\s*(\S+)\s*$")
ROLES = ("grid", "production", "inverter", "battery", "ignore")
ROLE_LABELS = {"grid": "Grid meter (import / export)", "production": "Production meter (solar)",
               "inverter": "Inverter (solar)", "battery": "Battery", "ignore": "Don't import"}
MAX_STEP = 3600        # s - coarser exports (daily) can't be split into TOU periods
MAX_COUNTER_GAP = 3 * 3600


class ImportError_(ValueError):
    pass


def _num(v):
    if v in (None, ""):
        return None
    try:
        return float(v)
    except ValueError:
        return None


def _epoch(s: str) -> float:
    try:
        t = dt.datetime.fromisoformat(s.strip())
    except ValueError:
        raise ImportError_(f"unreadable timestamp {s!r}") from None
    if t.tzinfo is None:
        t = t.astimezone()  # no offset: local time
    return t.timestamp()


def parse(text: str, name: str = "file") -> dict:
    """{device: {"cols": {measurement: [values]}, "t": [epoch]}} for one export."""
    rows = list(csv.reader(io.StringIO(text.lstrip("﻿"))))
    if len(rows) < 3 or not rows[0] or rows[0][0].strip().lower() != "timestamp":
        raise ImportError_(f"{name}: not a SolarEdge analysis export (first column must be Timestamp)")
    head = rows[0]
    cols = {}
    for i, c in enumerate(head[1:], 1):
        m = COL_RE.match(c)
        if m:
            cols[i] = (m.group(3), m.group(1).strip())
    if not cols:
        raise ImportError_(f"{name}: no device columns found")
    ts = []
    for r in rows[1:]:
        if r and r[0].strip():
            ts.append(_epoch(r[0]))
    data = rows[1:1 + len(ts)]
    devs: dict = {}
    for i, (dev, meas) in cols.items():
        d = devs.setdefault(dev, {"t": ts, "cols": {}})
        d["cols"][meas] = [_num(r[i]) if i < len(r) else None for r in data]
    return devs


def _col(d, *names):
    lower = {k.lower(): v for k, v in d["cols"].items()}
    for n in names:
        v = lower.get(n.lower())
        if v is not None and any(x is not None for x in v):
            return v
    return None


def _step(t: list) -> float:
    steps = [b - a for a, b in zip(t, t[1:]) if b > a]
    return statistics.median(steps) if steps else 0


def _kind(d) -> str:
    c = d["cols"]
    if any(k.lower().startswith(("state of energy", "soe", "battery", "charge", "discharge")) for k in c):
        return "battery"
    if "Lifetime Positive AC Energy" in c or "DC Voltage" in c:
        return "inverter"
    if any(k.startswith(("Export Active", "Import Active", "Active Power Total")) for k in c):
        return "meter"
    return "unknown"


def guess_role(dev: str, d) -> str:
    kind = _kind(d)
    if kind in ("battery", "inverter"):
        return kind
    if kind != "meter":
        return "ignore"
    # grid meters carry the house's night-time load; production meters see only inverter standby
    p = _col(d, "Active Power Total")
    night = [v for t, v in zip(d["t"], p or []) if v is not None and dt.datetime.fromtimestamp(t).hour < 5]
    if night and statistics.median(night) < -150:
        return "grid"
    return "production"


def _energy(d, step, counter, power, delta=()) -> list[tuple[float, float, float]]:
    """[(t0, t1, Wh)] per reading: per-interval energy ("... Delta") if the export has it, else
    counter differences where both ends exist, else average power."""
    t = d["t"]
    dl = _col(d, *delta) if delta else None
    if dl:
        return [(ti - step, ti, max(0.0, v)) for ti, v in zip(t, dl) if v is not None]
    cnt, pw = _col(d, *counter) if counter else None, _col(d, *power) if power else None
    out = []
    for i, ti in enumerate(t):
        if cnt and i and cnt[i] is not None and cnt[i - 1] is not None and 0 < ti - t[i - 1] <= MAX_COUNTER_GAP:
            delta = cnt[i] - cnt[i - 1]
            if delta >= 0:
                out.append((t[i - 1], ti, delta))
                continue
        if pw and pw[i] is not None and (not cnt or i == 0 or cnt[i] is None or cnt[i - 1] is None):
            out.append((ti - step, ti, max(0.0, pw[i]) * step / 3600))
    return out


def _avg_power(d, step, name, sign=1.0):
    p = _col(d, name)
    if not p:
        return []
    return [(t - step, t, sign * v) for t, v in zip(d["t"], p) if v is not None]


def device_series(d, role: str) -> dict:
    """{field: [(t0, t1, value)]}: energies in Wh (summed per bucket), powers in W (averaged)."""
    step = _step(d["t"])
    if role == "grid":
        return {"import_wh": _energy(d, step, ("Import Active Energy",), ("Import Active Power Total",)),
                "export_wh": _energy(d, step, ("Export Active Energy",), ("Export Active Power Total",)),
                "grid": _avg_power(d, step, "Active Power Total")}
    if role == "production":
        return {"solar_wh": _energy(d, step, ("Export Active Energy",), ("Export Active Power Total",)),
                "pv": [(a, b, max(0.0, v)) for a, b, v in _avg_power(d, step, "Active Power Total")]}
    if role == "inverter":
        return {"solar_wh": _energy(d, step, ("Lifetime Positive AC Energy", "Lifetime AC Energy"),
                                    ("Power", "Active Power")),
                "pv": [(a, b, max(0.0, v)) for a, b, v in _avg_power(d, step, "Power")]}
    if role == "battery":
        return {"charge_wh": _energy(d, step, ("Lifetime Charged Energy", "Lifetime Charge Energy"), ("Charge Power",),
                                     ("Charged Energy Delta", "Charge Energy Delta")),
                "discharge_wh": _energy(d, step, ("Lifetime Discharged Energy", "Lifetime Discharge Energy"),
                                        ("Discharge Power",), ("Discharged Energy Delta", "Discharge Energy Delta")),
                "soe": _avg_power(d, step, "State Of Energy")}
    return {}


def scan(files: list[tuple[str, str]]) -> list[dict]:
    """Describe the devices in the uploaded exports, with a guessed role each."""
    out = {}
    for name, text in files:
        for dev, d in parse(text, name).items():
            t = [x for x in d["t"]]
            step = _step(t)
            if dev in out:
                o = out[dev]
                o["start"], o["end"] = min(o["start"], t[0]), max(o["end"], t[-1])
                o["rows"] += len(t)
                continue
            out[dev] = {"device": dev, "kind": _kind(d), "role": guess_role(dev, d), "rows": len(t),
                        "step_s": round(step), "start": t[0], "end": t[-1],
                        "measurements": sorted(k for k, v in d["cols"].items() if any(x is not None for x in v)),
                        "too_coarse": step > MAX_STEP}
    for o in out.values():
        o["start"] = dt.datetime.fromtimestamp(o["start"]).isoformat(timespec="minutes")
        o["end"] = dt.datetime.fromtimestamp(o["end"]).isoformat(timespec="minutes")
        if o["too_coarse"]:
            o["role"] = "ignore"
    return sorted(out.values(), key=lambda o: ROLES.index(o["role"]))


def buckets(files: list[tuple[str, str]], roles: dict, bucket: int) -> dict:
    """{(bucket t, role): {field: value, "secs": covered seconds}} from the exports, using ``roles``."""
    sums: dict = defaultdict(lambda: defaultdict(float))
    avgs: dict = defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    covered: dict = defaultdict(float)
    for name, text in files:
        for dev, d in parse(text, name).items():
            role = roles.get(dev, "ignore")
            if role not in ROLES or role == "ignore":
                continue
            if _step(d["t"]) > MAX_STEP:
                raise ImportError_(f"{dev}: readings are {round(_step(d['t']) / 60)} minutes apart; export at "
                                   "5-minute, 15-minute or hourly resolution so energy can be split by time of use")
            for field, parts in device_series(d, role).items():
                energy = field.endswith("_wh")
                for t0, t1, v in parts:
                    span = t1 - t0
                    if span <= 0:
                        continue
                    b = int(t0 // bucket) * bucket
                    while b < t1:
                        ov = min(b + bucket, t1) - max(b, t0)
                        if ov > 0:
                            key = (b, role)
                            if energy:
                                sums[key][field] += v * ov / span
                                if field in ("import_wh", "solar_wh", "charge_wh"):
                                    covered[key] += ov
                            else:
                                a = avgs[key][field]
                                a[0] += v * ov
                                a[1] += ov
                        b += bucket
    out = {}
    for key in set(sums) | set(avgs):
        r = dict(sums.get(key, {}))
        for f, (s, w) in avgs.get(key, {}).items():
            if w:
                r[f] = s / w
        r["secs"] = min(float(bucket), covered.get(key, 0.0))
        out[key] = r
    return out
