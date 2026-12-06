#!/usr/bin/env python3
"""SolarEdge Modbus dashboard - web GUI for telemetry + settings.

    python3 app.py                                    # set the inverter IP in Settings -> Connection
    python3 app.py --inverter 192.168.1.50            # or give it on the command line
    python3 app.py --listen 0.0.0.0 --write-token s3cret

Dashboard: http://127.0.0.1:8050.  Connection settings saved from the GUI go to config.json;
--inverter/--port/--unit on the command line override that file.
"""
from __future__ import annotations

import argparse
import csv
import datetime as dt
import gzip
import json
import logging
import os
import re
import threading
import time
from collections import deque
from pathlib import Path

from flask import Flask, abort, jsonify, request, send_from_directory

from se_modbus import ModbusError, SolarEdge

HERE = Path(__file__).resolve().parent
log = logging.getLogger("se-gui")

HIST_FIELDS = ["t", "pv", "load", "grid", "battery", "soe", "ac_power"]
COUNTER_FIELDS = ["produced_wh", "imported_wh", "exported_wh"]  # lifetime meter counters, logged too
NO_TARGET = "No inverter configured - open Settings → Connection and enter its IP address"
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")
DAY_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.csv(\.gz)?$")
MAX_GAP = 300  # s - samples further apart than this are a logging gap, not integrated into energy totals


def _open_text(p: Path):
    return gzip.open(p, "rt", newline="") if p.suffix == ".gz" else p.open(newline="")


def summarize_csv(p: Path):
    """One pass over a day's log -> (1-minute averaged rows as tuples, energy totals in Wh)."""
    buckets, tot = {}, {"solar_wh": 0.0, "home_wh": 0.0, "import_wh": 0.0, "export_wh": 0.0,
                        "charge_wh": 0.0, "discharge_wh": 0.0, "pv_peak_w": 0.0, "hours": 0.0}
    prev, first, last = None, {}, {}
    with _open_text(p) as f:
        for row in csv.DictReader(f):
            for k in COUNTER_FIELDS:
                try:
                    v = float(row.get(k) or "nan")
                except ValueError:
                    continue
                if v == v and v > 0:
                    first.setdefault(k, v)
                    last[k] = v
            try:
                rec = [float(row[k]) if row.get(k) not in (None, "") else None for k in HIST_FIELDS]
            except (ValueError, TypeError):
                continue
            t = rec[0]
            if not t:
                continue
            b = buckets.setdefault(int(t // 60), [[0.0, 0] for _ in HIST_FIELDS[1:]])
            for i, v in enumerate(rec[1:]):
                if v is not None:
                    b[i][0] += v
                    b[i][1] += 1
            pv, load, grid, batt = rec[1], rec[2], rec[3], rec[4]
            if pv is not None:
                tot["pv_peak_w"] = max(tot["pv_peak_w"], pv)
            if prev is not None and 0 < t - prev[0] <= MAX_GAP:
                h = (t - prev[0]) / 3600
                tot["hours"] += h
                ppv, pload, pgrid, pbatt = prev[1], prev[2], prev[3], prev[4]
                if ppv is not None:
                    tot["solar_wh"] += max(ppv, 0) * h
                if pload is not None:
                    tot["home_wh"] += max(pload, 0) * h
                if pgrid is not None:
                    tot["export_wh" if pgrid > 0 else "import_wh"] += abs(pgrid) * h
                if pbatt is not None:
                    tot["charge_wh" if pbatt > 0 else "discharge_wh"] += abs(pbatt) * h
            prev = rec
    # meter counters keep counting through logging gaps, so prefer them for the grid/home totals
    d = {k: last[k] - first[k] for k in first if 0 <= last[k] - first[k] < 1e6}
    if "imported_wh" in d and "exported_wh" in d:
        tot["import_wh"], tot["export_wh"] = d["imported_wh"], d["exported_wh"]
        tot["metered"] = 1.0
        if "produced_wh" in d:  # home = everything the inverter(s) put out + grid import - export
            tot["home_wh"] = max(d["produced_wh"] + d["imported_wh"] - d["exported_wh"], 0)
    rows = [tuple([m * 60 + 59] + [(s / n if n else None) for s, n in b]) for m, b in sorted(buckets.items())]
    return rows, tot


def load_config(path: Path) -> dict:
    try:
        return json.loads(path.read_text())
    except (OSError, ValueError):
        return {}


def _sum_or_none(values):
    """Sum of counters, or None if any is missing (e.g. a battery that only reports state of charge)."""
    vals = list(values)
    return None if not vals or any(v is None for v in vals) else sum(vals)


METER_ROLES = {"grid": "Grid (import/export)", "production": "Production", "consumption": "Consumption",
               "ignore": "Ignore"}


def auto_role(option: str) -> str:
    o = option.lower()
    if "export" in o or "import" in o:
        return "grid"
    if "production" in o:
        return "production"
    if "consumption" in o:
        return "consumption"
    return "ignore"


def save_config(path: Path, cfg: dict):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(cfg, indent=2) + "\n")
    tmp.replace(path)


class Poller(threading.Thread):
    def __init__(self, se: SolarEdge | None, interval: float, data_dir: Path, meter_invert: bool,
                 meter_roles: dict | None = None, production_separate: bool = False,
                 battery_capacity_wh: float = 9700.0, battery_capacity_learned: bool = False,
                 retention_days: int = 90):
        super().__init__(daemon=True)
        self.retention_days = max(1, int(retention_days))
        self._day_cache: dict = {}  # day -> ((path, mtime), minute rows, totals)
        self._csv_fields: dict = {}  # today's log path -> its column list
        self._housekept = None
        self.meter_roles: dict = dict(meter_roles or {})   # serial -> role
        self.production_separate = production_separate     # production meter = extra PV not behind this inverter
        # batteries that only report SoC: power is estimated from the SoC slope x usable capacity
        self.battery_capacity_wh = float(battery_capacity_wh)
        self.battery_capacity_learned = battery_capacity_learned
        self.config_path: Path | None = None
        self._soc_hist: deque = deque(maxlen=600)
        self._polls: deque = deque(maxlen=400)  # (time, ok) for the link-quality figure
        self.last_ok: float | None = None
        self._learn = None  # night-time capacity calibration window
        self.se, self.interval, self.data_dir = se, interval, data_dir
        self.meter_sign = -1 if meter_invert else 1
        self.snapshot: dict = {"connected": False, "error": "starting up" if se else NO_TARGET}
        self.settings: dict = {}
        self.history: deque = deque(maxlen=int(86400 / interval) + 10)
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self._settings_due = 0.0
        self.full_settings: dict | None = None  # Current-settings tab snapshot
        self._full_due = True                   # re-read it on next successful poll
        self._baseline_path = data_dir / "baseline.json"
        self._baseline = self._load_json(self._baseline_path)
        data_dir.mkdir(parents=True, exist_ok=True)
        self._load_history()

    # ---- persistence
    @staticmethod
    def _load_json(p):
        try:
            return json.loads(p.read_text())
        except Exception:
            return {}

    def _csv_path(self, day):
        return self.data_dir / f"{day}.csv"

    def _day_file(self, day):
        """The day's log, plain or gzipped (older days are compressed), or None."""
        for p in (self._csv_path(day), self.data_dir / f"{day}.csv.gz"):
            if p.exists():
                return p
        return None

    def _day_summary(self, day):
        """Cached summarize_csv() for a logged day; re-read only if its file changed."""
        p = self._day_file(day)
        if p is None:
            return [], None
        key = (str(p), p.stat().st_mtime)
        hit = self._day_cache.get(day)
        if hit and hit[0] == key:
            return hit[1], hit[2]
        try:
            rows, tot = summarize_csv(p)
        except (OSError, EOFError, gzip.BadGzipFile) as e:
            log.warning("could not read %s: %s", p.name, e)
            return [], None
        self._day_cache[day] = (key, rows, tot)
        return rows, tot

    def logged_days(self):
        return sorted({m.group(1) for f in self.data_dir.iterdir() if (m := DAY_RE.match(f.name))})

    def housekeep(self):
        """Gzip logs older than yesterday and delete those past the retention period."""
        today = dt.date.today()
        keep_from = (today - dt.timedelta(days=self.retention_days)).isoformat()
        plain_until = (today - dt.timedelta(days=1)).isoformat()
        for f in sorted(self.data_dir.iterdir()):
            m = DAY_RE.match(f.name)
            if not m:
                continue
            day = m.group(1)
            try:
                if day < keep_from:
                    f.unlink()
                    self._day_cache.pop(day, None)
                    log.info("history: deleted %s (older than %d days)", f.name, self.retention_days)
                elif day < plain_until and not m.group(2):
                    gz = f.with_name(f.name + ".gz")
                    tmp = f.with_name(f.name + ".gz.tmp")
                    with f.open("rb") as src, gzip.open(tmp, "wb", compresslevel=6) as dst:
                        while chunk := src.read(1 << 20):
                            dst.write(chunk)
                    tmp.replace(gz)
                    f.unlink()
            except OSError as e:
                log.warning("history housekeeping failed on %s: %s", f.name, e)

    def range_rows(self, start):
        """Rows from `start` (epoch s) to now: 1-minute averages from the day logs, live rows for the last 24 h."""
        with self.lock:
            live = list(self.history)
        live_from = live[0]["t"] if live else time.time()
        out = []
        d, last = dt.date.fromtimestamp(start), dt.date.fromtimestamp(live_from)
        while d <= last:
            rows, _ = self._day_summary(d.isoformat())
            out.extend(dict(zip(HIST_FIELDS, r)) for r in rows if start <= r[0] < live_from)
            d += dt.timedelta(days=1)
        out.extend(r for r in live if r["t"] >= start)
        return out

    def daily_totals(self, days):
        today = dt.date.today()
        out = []
        for i in range(days - 1, -1, -1):
            day = (today - dt.timedelta(days=i)).isoformat()
            _, tot = self._day_summary(day)
            if tot is not None:
                out.append({"day": day, "partial": i == 0, **{k: round(v, 1) for k, v in tot.items()}})
        return out

    def _load_history(self):
        cutoff = time.time() - 86400
        today = dt.date.today()
        for day in (today - dt.timedelta(days=1), today):
            p = self._csv_path(day.isoformat())
            if not p.exists():
                continue
            with p.open() as f:
                for row in csv.DictReader(f):
                    try:
                        rec = {k: (float(row[k]) if row.get(k) not in (None, "") else None) for k in HIST_FIELDS}
                    except ValueError:
                        continue
                    if rec["t"] and rec["t"] >= cutoff:
                        self.history.append(rec)

    def _append_csv(self, rec, counters=None):
        p = self._csv_path(dt.date.fromtimestamp(rec["t"]).isoformat())
        fields = self._csv_fields.get(p)
        if fields is None:  # a log started by an older version keeps its original columns
            try:
                with p.open() as f:
                    fields = f.readline().strip().split(",")
            except OSError:
                fields = None
            if not fields or fields == [""]:
                fields = None
            self._csv_fields = {p: fields or HIST_FIELDS + COUNTER_FIELDS}
        fields = self._csv_fields[p]
        row = {**rec, **(counters or {})}
        with p.open("a", newline="") as f:
            w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
            if f.tell() == 0:
                w.writeheader()
            w.writerow({k: ("" if row.get(k) is None else round(row[k], 2)) for k in fields})

    # ---- energy counters for "today"
    def _today(self, counters):
        day = dt.date.today().isoformat()
        base = self._baseline.get(day)
        if base is None:
            base = {k: v for k, v in counters.items() if v is not None}
            base["_since"] = time.time()
            self._baseline = {day: base}
            self._baseline_path.write_text(json.dumps(self._baseline))
        else:  # adopt counters that appeared later (meter discovered) or went backwards (device swap/reset)
            changed = False
            if "_since" not in base:  # baseline from an older version: start = first row of today's log
                try:
                    with self._csv_path(day).open() as f:
                        f.readline()
                        base["_since"] = float(f.readline().split(",")[0])
                except (OSError, ValueError, IndexError):
                    base["_since"] = time.time()
                changed = True
            for k, v in counters.items():
                if v is not None and (k not in base or v < base[k]):
                    base[k], changed = v, True
            if changed:
                self._baseline_path.write_text(json.dumps(self._baseline))
        return {k: (v - base[k] if v is not None and k in base else None) for k, v in counters.items()}

    def switch(self, new_se: SolarEdge):
        """Point the poller at a different inverter (called from the Connection settings)."""
        with self.lock:
            old, self.se = self.se, new_se
            self.settings = {}
            self.snapshot = {"connected": False, "error": "connecting…", "time": time.time()}
            # lifetime counters belong to the old device; start today's totals fresh
            self._baseline = {}
            try:
                self._baseline_path.unlink()
            except OSError:
                pass
        self._settings_due = 0
        self.full_settings, self._full_due = None, True
        if old is not None and old is not new_se:
            try:
                old.close()
            except Exception:
                pass
        self.wake.set()

    def refresh_full(self, se: SolarEdge) -> dict:
        """Read every configuration register for the Current settings tab."""
        sections = se.read_all_settings()
        for sec in sections:  # add the dashboard's own role for each meter
            if sec["title"].startswith("Meter") and sec["rows"]:
                vals = {r["label"]: r["value"] for r in sec["rows"]}
                sn = vals.get("Serial number", "")
                role = self.meter_roles.get(sn) or auto_role(vals.get("Function (reported)", ""))
                src = "set in Settings → Meters" if sn in self.meter_roles else "auto-detected"
                sec["rows"].append({"label": "Dashboard role", "value": f"{METER_ROLES[role]} ({src})",
                                    "addr": None, "raw": None, "key": None})
        full = {"time": time.time(), "target": f"{se.host}:{se.port} unit {se.unit}", "sections": sections}
        if se is self.se:
            with self.lock:
                self.full_settings = full
            self._full_due = False
        return full

    # ---- battery power estimate (for batteries that only report state of charge)
    def _estimate_battery(self, t, soc, dc):
        """Split the inverter's DC input into solar and battery when the battery only reports SoC.
        Returns (battery W, +charge / -discharge; solar W) or (None, None) while warming up.

        DC input = solar - battery charge. Over a 5-minute window the SoC change gives the battery's
        energy, so average solar = average DC + average charge power. Solar changes slowly while the
        battery follows load steps (self-consumption), so: solar now = window average, battery now =
        solar - DC now. Average solar ~0 means night: everything is battery and tracks DC instantly."""
        if soc is None:
            return None, None
        if self._soc_hist and (t - self._soc_hist[-1][0] > 300 or abs(soc - self._soc_hist[-1][1]) > 2):
            self._soc_hist.clear()  # long outage or SoC jump: old samples would distort the slope
        self._soc_hist.append((t, soc, dc))
        while self._soc_hist and t - self._soc_hist[0][0] > 300:  # 5 minute window
            self._soc_hist.popleft()
        self._learn_capacity(t, soc, dc)
        pts = list(self._soc_hist)
        span_t = pts[-1][0] - pts[0][0]
        if len(pts) < 5 or span_t < 90:
            return None, None  # not enough history yet - don't guess the solar/battery split

        socs = [p[1] for p in pts]
        if max(socs) - min(socs) < 0.015:  # SoC hasn't moved more than one count: battery idle
            pv = max(0.0, dc)
            return 0.0, (pv if pv >= 20 else 0.0)

        # least-squares SoC slope (robust to the 0.01 % quantisation) -> average battery power
        n = len(pts)
        mt = sum(p[0] for p in pts) / n
        ms = sum(socs) / n
        den = sum((p[0] - mt) ** 2 for p in pts)
        slope = sum((p[0] - mt) * (p[1] - ms) for p in pts) / den if den else 0.0  # % per second
        batt_avg = slope * 36.0 * self.battery_capacity_wh                          # W, + charging
        # time-weighted average DC input over the same window
        e_dc = sum((b[0] - a[0]) * (a[2] + b[2]) / 2 for a, b in zip(pts, pts[1:]))
        dc_avg = e_dc / span_t
        pv_avg = dc_avg + batt_avg
        if pv_avg < max(30.0, 0.08 * abs(dc_avg)):   # no meaningful solar: all DC is battery
            return -dc, 0.0
        pv = max(0.0, pv_avg)
        return pv - dc, pv

    def _learn_capacity(self, t, soc, dc):
        """Between 22:00 and 04:00 there is no sun, so all DC input is battery discharge:
        capacity = DC energy / SoC drop. Learned over >=3 % of SoC, then smoothed and saved."""
        hour = dt.datetime.fromtimestamp(t).hour
        dark = hour >= 22 or hour < 4
        if not dark or dc < 150:
            self._learn = None
            return
        if self._learn is None:
            self._learn = {"t": t, "soc0": soc, "wh": 0.0}
            return
        L = self._learn
        L["wh"] += dc * (t - L["t"]) / 3600
        L["t"] = t
        drop = L["soc0"] - soc
        if drop >= 3.0:
            cap = L["wh"] / drop * 100
            if 2000 <= cap <= 60000:
                old = self.battery_capacity_wh
                new = cap if not self.battery_capacity_learned else 0.7 * old + 0.3 * cap
                self.battery_capacity_wh, self.battery_capacity_learned = round(new), True
                log.info("battery capacity learned: %.0f Wh this window -> using %.0f Wh", cap, new)
                if self.config_path:
                    try:
                        cfg = load_config(self.config_path)
                        cfg.update(battery_capacity_wh=self.battery_capacity_wh, battery_capacity_learned=True)
                        save_config(self.config_path, cfg)
                    except OSError as e:
                        log.warning("could not save learned capacity: %s", e)
            self._learn = {"t": t, "soc0": soc, "wh": 0.0}

    def _record_poll(self, ok):
        now = time.time()
        self._polls.append((now, ok))
        if ok:
            self.last_ok = now
            with self.lock:
                self.snapshot["link_ok_pct"] = self.link_ok_pct()

    def link_ok_pct(self):
        """Share of successful polls over the last 5 minutes."""
        now = time.time()
        recent = [ok for ts, ok in self._polls if now - ts <= 300]
        return round(100 * sum(recent) / len(recent)) if recent else None

    # ---- main loop
    def poll_once(self):
        se = self.se
        t = time.time()
        inv = se.read_inverter()
        meters = se.read_meters()
        batts = se.read_batteries()
        if se is not self.se:  # connection switched mid-poll - discard
            return
        if t >= self._settings_due:
            try:
                s = se.read_settings()
                with self.lock:
                    self.settings = s
            except ModbusError as e:
                log.warning("settings read failed: %s", e)
            self._settings_due = t + 30
        if self._full_due:
            try:
                self.refresh_full(se)
            except ModbusError as e:
                log.warning("full settings read failed: %s", e)

        # assign meter roles: saved per-serial choice first, else what the meter reports in its option field
        for m in meters:
            m["auto_role"] = auto_role(m["option"])
            m["role"] = self.meter_roles.get(m["serial"], m["auto_role"])
        by_role = lambda r: next((m for m in meters if m["role"] == r), None)  # noqa: E731
        grid_meter, prod_meter, cons_meter = by_role("grid"), by_role("production"), by_role("consumption")
        grid = grid_meter["power"] * self.meter_sign if grid_meter and grid_meter["power"] is not None else None
        prod_sign = -1 if prod_meter and (prod_meter["import_wh"] or 0) > (prod_meter["export_wh"] or 0) else 1
        production = prod_meter["power"] * prod_sign if prod_meter and prod_meter["power"] is not None else None
        prod_meter_wh = (max(prod_meter["export_wh"] or 0, prod_meter["import_wh"] or 0)
                         if prod_meter else None)  # CT orientation varies: production is the counter that grows
        separate = bool(self.production_separate and production is not None)
        soe = (sum(b["soe"] or 0 for b in batts) / len(batts)) if batts else None
        ac = inv["ac_power"] or 0.0
        if inv["status_code"] in (2, 1):  # sleeping/off - scaled leftovers are meaningless
            ac = max(ac, 0.0)
        dc = inv["dc_power"] if inv["dc_power"] is not None else ac
        estimated = bool(batts) and all(b["power"] is None for b in batts)
        if estimated:
            batt_power, pv = self._estimate_battery(t, soe, dc)
            for b in batts:
                b["power"], b["power_estimated"] = batt_power, True
        else:
            batt_power = sum(b["power"] or 0 for b in batts) if batts else None
            pv = max(0.0, dc + (batt_power or 0.0))
        if inv["status_code"] == 2 and not batts:
            pv = 0.0
        if separate:  # an additional PV system's output joins the house bus outside this inverter
            pv += production
        if cons_meter and cons_meter["power"] is not None:
            load = abs(cons_meter["power"])
        elif grid is not None:
            inv_out = production if (production is not None and not separate) else ac
            load = inv_out + (production if separate else 0.0) - grid
        else:
            load = None

        counters = {
            "produced_wh": (inv["lifetime_wh"] or 0) + prod_meter_wh if separate else inv["lifetime_wh"],
            "produced_meter_wh": prod_meter_wh,
            "exported_wh": grid_meter["export_wh"] if grid_meter else None,
            "imported_wh": grid_meter["import_wh"] if grid_meter else None,
            "charged_wh": _sum_or_none(b["lifetime_charged_wh"] for b in batts),
            "discharged_wh": _sum_or_none(b["lifetime_discharged_wh"] for b in batts),
        }
        if self.meter_sign < 0 and grid_meter:
            counters["exported_wh"], counters["imported_wh"] = counters["imported_wh"], counters["exported_wh"]
        today = self._today(counters)
        base = self._baseline.get(dt.date.today().isoformat(), {})
        today["since"] = base.get("_since")
        if estimated and batt_power is not None:
            last = getattr(self, "_batt_int_t", None)
            if last is not None and 0 < t - last <= 300:
                wh = batt_power * (t - last) / 3600
                key = "_charged" if wh > 0 else "_discharged"
                base[key] = base.get(key, 0.0) + abs(wh)
            self._batt_int_t = t
            if base:
                today["charged_wh"] = round(base.get("_charged", 0.0))
                today["discharged_wh"] = round(base.get("_discharged", 0.0))
                today["battery_estimated"] = True
                if t - getattr(self, "_base_saved", 0) > 60:
                    self._baseline_path.write_text(json.dumps(self._baseline))
                    self._base_saved = t
        if today.get("produced_wh") is not None and today.get("exported_wh") is not None:
            prod, exp, imp = today["produced_wh"], today["exported_wh"], today["imported_wh"] or 0
            today["consumed_wh"] = prod - exp + imp
            today["self_consumption_pct"] = (100 * (prod - exp) / prod) if prod > 0 else None
            today["self_sufficiency_pct"] = (100 * (prod - exp) / (prod - exp + imp)) if (prod - exp + imp) > 0 else None

        rec = {"t": t, "pv": pv, "load": load, "grid": grid, "battery": batt_power, "soe": soe, "ac_power": ac}
        snap = {
            "connected": True, "error": None, "time": t, "last_ok": t,
            "target": f"{se.host}:{se.port} unit {se.unit}",
            "flow": {**{k: rec[k] for k in ("pv", "load", "grid", "battery", "soe")}, "production_meter": production},
            "inverter": inv, "meters": meters, "batteries": batts,
            "grid_meter_index": grid_meter["index"] if grid_meter else None,
            "production_meter_index": prod_meter["index"] if prod_meter else None,
            "production_separate": separate,
            "battery_estimated": estimated,
            "battery_capacity_wh": self.battery_capacity_wh if estimated else None,
            "battery_capacity_learned": self.battery_capacity_learned,
            "today": today, "lifetime": counters,
        }
        with self.lock:
            self.snapshot = snap
            self.history.append(rec)
        try:
            self._append_csv(rec, counters)
        except OSError as e:
            log.warning("csv log failed: %s", e)

    def run(self):
        backoff = self.interval
        while True:
            if self._housekept != dt.date.today():
                self._housekept = dt.date.today()
                self.housekeep()
            if self.se is None:
                with self.lock:
                    self.snapshot = {"connected": False, "error": NO_TARGET, "time": time.time()}
                self.wake.wait(self.interval)
                self.wake.clear()
                continue
            try:
                self.poll_once()
                backoff = self.interval
                self._record_poll(True)
            except Exception as e:  # keep the dashboard alive no matter what
                log.warning("poll failed: %s", e)
                self._record_poll(False)
                with self.lock:
                    self.snapshot = {**self.snapshot, "connected": False, "error": str(e), "time": time.time(),
                                     "link_ok_pct": self.link_ok_pct()}
                try:
                    if self.se is not None:
                        self.se.close()
                except Exception:
                    pass
                backoff = min(backoff * 1.5, 10)  # lossy links recover in seconds - keep retrying
            self.wake.wait(backoff)
            self.wake.clear()


def downsample(rows, max_points, start=None):
    """Average rows into at most max_points equal-width time bins (empty bins are dropped, so gaps stay gaps)."""
    if len(rows) <= max_points:
        return rows
    t0 = rows[0]["t"] if start is None else min(start, rows[0]["t"])
    width = max((rows[-1]["t"] - t0) / max_points, 1e-9)
    bins: dict = {}
    for r in rows:
        bins.setdefault(min(int((r["t"] - t0) / width), max_points - 1), []).append(r)
    out = []
    for _, chunk in sorted(bins.items()):
        rec = {"t": chunk[-1]["t"]}
        for k in HIST_FIELDS[1:]:
            vals = [c[k] for c in chunk if c[k] is not None]
            rec[k] = sum(vals) / len(vals) if vals else None
        out.append(rec)
    return out


def create_app(poller: Poller, read_only: bool, write_token: str | None, config_path: Path):
    app = Flask(__name__, static_folder=None)

    def require_token():
        if write_token and request.headers.get("X-Write-Token") != write_token:
            abort(401, "bad or missing write token")

    def current_se() -> SolarEdge:
        se = poller.se
        if se is None:
            raise ModbusError(NO_TARGET)
        return se

    @app.get("/")
    def index():
        return send_from_directory(HERE / "static", "index.html")

    @app.get("/static/<path:p>")
    def static_files(p):
        return send_from_directory(HERE / "static", p)

    @app.get("/api/data")
    def data():
        with poller.lock:
            return jsonify(poller.snapshot)

    @app.get("/api/history")
    def history():
        minutes = min(float(request.args.get("minutes", 60)), poller.retention_days * 1440.0)
        points = max(10, min(int(request.args.get("points", 600)), 5000))
        cutoff = time.time() - minutes * 60
        if minutes <= 1440:
            with poller.lock:
                rows = [r for r in poller.history if r["t"] >= cutoff]
        else:
            rows = poller.range_rows(cutoff)
        return jsonify(downsample(rows, points, cutoff))

    @app.get("/api/daily")
    def daily():
        days = max(1, min(int(request.args.get("days", 30)), poller.retention_days))
        return jsonify({"retention_days": poller.retention_days, "days": poller.daily_totals(days),
                        "first_day": next(iter(poller.logged_days()), None)})

    @app.get("/api/settings")
    def settings():
        with poller.lock:
            vals = dict(poller.settings)
        all_defs = poller.se.setting_defs() if poller.se is not None else {}
        defs = {k: dict(d) for k, d in all_defs.items() if k in vals}
        return jsonify({"read_only": read_only, "token_required": bool(write_token),
                        "definitions": defs, "values": vals})

    @app.post("/api/settings/<key>")
    def write_setting(key):
        if read_only:
            abort(403, "dashboard started with --read-only")
        require_token()
        body = request.get_json(force=True, silent=True) or {}
        if "value" not in body:
            abort(400, "missing value")
        try:
            before = poller.settings.get(key)
            after = current_se().write_setting(key, body["value"])
        except (ValueError, ModbusError) as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        log.warning("SETTING WRITE %s: %r -> requested %r, read back %r (from %s)",
                    key, before, body["value"], after, request.remote_addr)
        with poller.lock:
            poller.settings[key] = after
        poller._full_due = True
        poller.wake.set()
        return jsonify({"ok": True, "key": key, "before": before, "value": after})

    @app.get("/api/raw")
    def raw():
        try:
            addr = int(request.args["addr"], 0)
            count = max(1, min(125, int(request.args.get("count", 10))))
            regs = current_se().read(addr, count)
        except (KeyError, ValueError):
            return jsonify({"ok": False, "error": "addr (dec or 0x hex) and count 1-125 required"}), 400
        except ModbusError as e:
            return jsonify({"ok": False, "error": str(e)}), 400
        return jsonify({"ok": True, "addr": addr, "registers": regs})

    @app.get("/api/connection")
    def connection_get():
        se = poller.se
        with poller.lock:
            snap = poller.snapshot
        return jsonify({"host": se.host if se else "", "port": se.port if se else 1502,
                        "unit": se.unit if se else 1, "connected": bool(snap.get("connected")),
                        "error": snap.get("error"), "config_file": str(config_path),
                        "token_required": bool(write_token)})

    @app.post("/api/connection")
    def connection_set():
        require_token()
        body = request.get_json(force=True, silent=True) or {}
        host = str(body.get("host", "")).strip()
        try:
            port, unit = int(body.get("port", 1502)), int(body.get("unit", 1))
        except (TypeError, ValueError):
            return jsonify({"ok": False, "error": "port and unit id must be whole numbers"}), 400
        if not HOST_RE.match(host):
            return jsonify({"ok": False, "error": "enter a valid IP address or hostname"}), 400
        if not 1 <= port <= 65535:
            return jsonify({"ok": False, "error": "port must be 1-65535"}), 400
        if not 1 <= unit <= 247:
            return jsonify({"ok": False, "error": "unit id must be 1-247"}), 400
        action = body.get("action", "test")

        # SolarEdge accepts only one Modbus TCP client: release ours while testing the same box
        cur = poller.se
        same = cur is not None and cur.host == host and cur.port == port
        candidate = SolarEdge(host, port, unit)
        info, err = None, None
        try:
            if same:
                with cur.lock:
                    cur.close()
                    info = candidate.read_inverter()
            else:
                info = candidate.read_inverter()
        except Exception as e:
            err = str(e)

        if action == "test" or (err and not body.get("force")):
            candidate.close()
            if err:
                return jsonify({"ok": False, "error": err, "can_force": action == "save"})
            return jsonify({"ok": True, "saved": False, "model": info["model"], "serial": info["serial"],
                            "version": info["version"]})

        if action != "save":
            candidate.close()
            return jsonify({"ok": False, "error": f"unknown action {action!r}"}), 400
        cfg = load_config(config_path)
        cfg.update(host=host, port=port, unit=unit)
        try:
            save_config(config_path, cfg)
        except OSError as e:
            candidate.close()
            return jsonify({"ok": False, "error": f"could not write {config_path}: {e}"}), 500
        poller.switch(candidate)
        log.warning("CONNECTION changed to %s:%d unit %d (from %s)", host, port, unit, request.remote_addr)
        return jsonify({"ok": True, "saved": True, "error": err,
                        **({"model": info["model"], "serial": info["serial"], "version": info["version"]} if info else {})})

    @app.get("/api/current-settings")
    def current_settings():
        with poller.lock:
            full, snap = poller.full_settings, poller.snapshot
        if full is None:
            return jsonify({"sections": None, "connected": bool(snap.get("connected")), "error": snap.get("error")})
        return jsonify(full)

    @app.post("/api/current-settings/refresh")
    def current_settings_refresh():
        try:
            return jsonify(poller.refresh_full(current_se()))
        except ModbusError as e:
            return jsonify({"sections": None, "error": str(e)}), 503

    @app.get("/api/meter-config")
    def meter_config_get():
        with poller.lock:
            meters = poller.snapshot.get("meters") or []
        return jsonify({"roles": METER_ROLES, "assigned": poller.meter_roles,
                        "production_separate": poller.production_separate,
                        "battery_capacity_wh": poller.battery_capacity_wh,
                        "battery_capacity_learned": poller.battery_capacity_learned,
                        "meters": [{k: m.get(k) for k in ("index", "serial", "model", "manufacturer", "option",
                                                          "auto_role", "role", "power")} for m in meters]})

    @app.post("/api/meter-config")
    def meter_config_set():
        require_token()
        body = request.get_json(force=True, silent=True) or {}
        roles = body.get("assigned", {})
        if not isinstance(roles, dict) or any(r not in METER_ROLES or not str(sn).strip() for sn, r in roles.items()):
            return jsonify({"ok": False, "error": f"roles must map serial -> one of {list(METER_ROLES)}"}), 400
        picked = [r for r in roles.values() if r != "ignore"]
        dupes = {r for r in picked if picked.count(r) > 1}
        if dupes:
            return jsonify({"ok": False, "error": "only one meter per role: " + ", ".join(METER_ROLES[d] for d in dupes)}), 400
        cfg = load_config(config_path)
        cfg["meter_roles"] = {str(k).strip(): v for k, v in roles.items()}
        cfg["production_separate"] = bool(body.get("production_separate", False))
        if body.get("battery_capacity_wh") not in (None, ""):
            try:
                cap = float(body["battery_capacity_wh"])
            except (TypeError, ValueError):
                return jsonify({"ok": False, "error": "battery capacity must be a number (Wh)"}), 400
            if not 1000 <= cap <= 100000:
                return jsonify({"ok": False, "error": "battery capacity must be 1–100 kWh"}), 400
            if abs(cap - poller.battery_capacity_wh) > 1:  # user override: stop treating it as learned
                cfg["battery_capacity_wh"], cfg["battery_capacity_learned"] = cap, False
                poller.battery_capacity_wh, poller.battery_capacity_learned = cap, False
        try:
            save_config(config_path, cfg)
        except OSError as e:
            return jsonify({"ok": False, "error": f"could not write {config_path}: {e}"}), 500
        poller.meter_roles = cfg["meter_roles"]
        if poller.production_separate != cfg["production_separate"]:
            # "produced" changes meaning - restart today's production counter from now
            for base in poller._baseline.values():
                base.pop("produced_wh", None)
        poller.production_separate = cfg["production_separate"]
        poller._full_due = True
        log.warning("METER ROLES set to %s, production_separate=%s", poller.meter_roles, poller.production_separate)
        poller.wake.set()
        return jsonify({"ok": True})

    @app.post("/api/rediscover")
    def rediscover():
        if poller.se is not None:
            poller.se.rediscover()
        poller._settings_due = 0
        poller._full_due = True
        poller.wake.set()
        return jsonify({"ok": True})

    return app


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inverter", help="inverter IP/hostname (overrides config.json; env SE_HOST)")
    ap.add_argument("--port", type=int, help="Modbus TCP port (default 1502)")
    ap.add_argument("--unit", type=int, help="Modbus unit/device id (default 1)")
    ap.add_argument("--config", default=str(HERE / "config.json"), help="connection config file (written by the GUI)")
    ap.add_argument("--interval", type=float, default=3.0, help="poll interval seconds (default 3)")
    ap.add_argument("--listen", default="127.0.0.1", help="web bind address (0.0.0.0 for LAN access)")
    ap.add_argument("--web-port", type=int, default=8050)
    ap.add_argument("--read-only", action="store_true", help="disable all settings writes")
    ap.add_argument("--write-token", default=os.environ.get("SE_WRITE_TOKEN"),
                    help="require this token for settings writes (recommended with --listen 0.0.0.0)")
    ap.add_argument("--meter-invert", action="store_true",
                    help="flip grid meter sign if import/export show reversed")
    ap.add_argument("--data-dir", default=str(HERE / "data"), help="where CSV history is stored")
    ap.add_argument("--retention-days", type=int, default=int(os.environ.get("SE_RETENTION_DAYS", 90)),
                    help="delete history older than this many days (default 90; env SE_RETENTION_DAYS)")
    a = ap.parse_args()
    config_path = Path(a.config)
    cfg = load_config(config_path)
    host = a.inverter or cfg.get("host") or os.environ.get("SE_HOST")
    port = a.port or cfg.get("port") or int(os.environ.get("SE_PORT", 1502))
    unit = a.unit or cfg.get("unit") or int(os.environ.get("SE_UNIT", 1))

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("pymodbus").setLevel(logging.CRITICAL)
    if a.listen not in ("127.0.0.1", "localhost") and not (a.read_only or a.write_token):
        log.warning("Listening on %s with writes enabled and NO token - anyone on the network can change "
                    "inverter settings. Consider --write-token or --read-only.", a.listen)

    se = SolarEdge(host, port, unit) if host else None
    poller = Poller(se, a.interval, Path(a.data_dir), a.meter_invert,
                    cfg.get("meter_roles"), bool(cfg.get("production_separate", False)),
                    float(cfg.get("battery_capacity_wh", 9700)), bool(cfg.get("battery_capacity_learned", False)),
                    a.retention_days)
    poller.config_path = config_path
    poller.start()
    app = create_app(poller, a.read_only, a.write_token, config_path)
    log.info("Dashboard: http://%s:%d  (inverter %s)", a.listen, a.web_port,
             f"{host}:{port} unit {unit}" if host else "not configured - set it in Settings")
    app.run(host=a.listen, port=a.web_port, threaded=True)


if __name__ == "__main__":
    main()
