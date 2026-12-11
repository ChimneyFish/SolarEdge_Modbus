"""Background thread: polls the inverter, keeps the live snapshot and logs every sample to the store."""
from __future__ import annotations

import datetime as dt
import logging
import threading
import time
from collections import deque

from .energy import METER_ROLES, BatteryEstimator, FlowConfig, auto_role, compute_flow
from .modbus import ModbusError, SolarEdge
from .store import Store

log = logging.getLogger("se-gui")

NO_TARGET = "No inverter configured - open Settings → Connection and enter its IP address"
LIVE_FIELDS = ["t", "pv", "load", "grid", "battery", "soe", "ac_power"]


class Poller(threading.Thread):
    def __init__(self, se: SolarEdge | None, interval: float, store: Store, flow: FlowConfig,
                 estimator: BatteryEstimator):
        super().__init__(daemon=True, name="poller")
        self.se, self.interval, self.store = se, interval, store
        self.flow, self.estimator = flow, estimator
        self.lock = threading.Lock()
        self.wake = threading.Event()
        self.snapshot: dict = {"connected": False, "error": "starting up" if se else NO_TARGET}
        self.settings: dict = {}
        self.full_settings: dict | None = None  # Current-settings tab snapshot
        self._full_due = True                   # re-read it on the next successful poll
        self._settings_due = 0.0
        self._polls: deque = deque(maxlen=400)  # (time, ok) for the link-quality figure
        self._housekept = None
        self.last_ok: float | None = None
        # last 24 h for the live chart, restored from the raw samples
        self.history: deque = deque(maxlen=int(86400 / interval) + 10)
        for r in store.raw(time.time() - 86400):
            self.history.append({k: r.get(k) for k in LIVE_FIELDS})

    # ---- connection & settings
    def switch(self, new_se: SolarEdge):
        """Point the poller at a different inverter (called from the Connection settings)."""
        with self.lock:
            old, self.se = self.se, new_se
            self.settings = {}
            self.snapshot = {"connected": False, "error": "connecting…", "time": time.time()}
        self.store.reset_continuity()  # the new device's lifetime counters are unrelated to the old one's
        self.estimator.reset()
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
                role = self.flow.meter_roles.get(sn) or auto_role(vals.get("Function (reported)", ""))
                src = "set in Settings → Meters" if sn in self.flow.meter_roles else "auto-detected"
                sec["rows"].append({"label": "Dashboard role", "value": f"{METER_ROLES[role]} ({src})",
                                    "addr": None, "raw": None, "key": None})
        full = {"time": time.time(), "target": f"{se.host}:{se.port} unit {se.unit}", "sections": sections}
        if se is self.se:
            with self.lock:
                self.full_settings = full
            self._full_due = False
        return full

    def request_refresh(self):
        self._settings_due = 0
        self._full_due = True
        self.wake.set()

    # ---- link quality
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

        f = compute_flow(t, inv, meters, batts, self.flow, self.estimator)
        s = f["sample"]
        snap = {
            "connected": True, "error": None, "time": t, "last_ok": t,
            "target": f"{se.host}:{se.port} unit {se.unit}",
            "flow": {**{k: s[k] for k in ("pv", "load", "grid", "battery", "soe")}, "production_meter": f["production"]},
            "inverter": inv, "meters": meters, "batteries": batts,
            "grid_meter_index": f["grid_meter"]["index"] if f["grid_meter"] else None,
            "production_meter_index": f["prod_meter"]["index"] if f["prod_meter"] else None,
            "production_separate": f["separate"],
            "battery_estimated": f["estimated"],
            "battery_capacity_wh": self.estimator.capacity_wh if f["estimated"] else None,
            "battery_capacity_learned": self.estimator.learned,
            "lifetime": f["counters"],
        }
        with self.lock:
            snap["link_ok_pct"] = self.snapshot.get("link_ok_pct")
            self.snapshot = snap
            self.history.append({k: s[k] for k in LIVE_FIELDS})
        try:
            self.store.add_sample(s)
        except Exception as e:  # sqlite3 errors, full disk: keep polling
            log.warning("history write failed: %s", e)

    def run(self):
        backoff = self.interval
        while True:
            if self._housekept != dt.date.today():
                self._housekept = dt.date.today()
                try:
                    self.store.housekeep()
                except Exception as e:
                    log.warning("history housekeeping failed: %s", e)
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
