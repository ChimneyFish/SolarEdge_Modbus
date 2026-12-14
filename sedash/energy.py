"""Power flow (solar / home / grid / battery) from raw device readings, and the battery power estimate.

Pure computation: no I/O, so it is unit-testable without an inverter.
"""
from __future__ import annotations

import datetime as dt
import logging
from collections import deque
from dataclasses import dataclass, field

log = logging.getLogger("se-gui")

METER_ROLES = {"grid": "Grid (import/export)", "production": "Production", "consumption": "Consumption",
               "ignore": "Ignore"}


def auto_role(option: str) -> str:
    """Role from what the meter reports in its 'option' field (e.g. 'Export+Import', 'Production')."""
    o = (option or "").lower()
    if "export" in o or "import" in o:
        return "grid"
    if "production" in o:
        return "production"
    if "consumption" in o:
        return "consumption"
    return "ignore"


def _sum_or_none(values):
    """Sum of counters, or None if any is missing (e.g. a battery that only reports state of charge)."""
    vals = list(values)
    return None if not vals or any(v is None for v in vals) else sum(vals)


class BatteryEstimator:
    """Battery power for batteries that only report state of charge (SunSpec 713).

    DC input = solar - battery charge. Over a 5-minute window the SoC change gives the battery's energy,
    so average solar = average DC + average charge power. Solar changes slowly while the battery follows
    load steps (self-consumption), so: solar now = window average, battery now = solar - DC now.
    Average solar ~0 means night: everything is battery and tracks DC instantly.

    Usable capacity is learned between 22:00 and 04:00 (no sun: all DC input is battery discharge)."""

    WINDOW = 300

    def __init__(self, capacity_wh: float = 9700.0, learned: bool = False, on_learned=None):
        self.capacity_wh = float(capacity_wh)
        self.learned = learned
        self.on_learned = on_learned  # callback(capacity_wh) to persist a learned value
        self._hist: deque = deque(maxlen=600)
        self._learn = None

    def reset(self):
        self._hist.clear()
        self._learn = None

    def estimate(self, t, soc, dc):
        """-> (battery W, +charge / -discharge; solar W), or (None, None) while warming up."""
        if soc is None:
            return None, None
        h = self._hist
        if h and (t - h[-1][0] > self.WINDOW or abs(soc - h[-1][1]) > 2):
            h.clear()  # long outage or SoC jump: old samples would distort the slope
        h.append((t, soc, dc))
        while h and t - h[0][0] > self.WINDOW:
            h.popleft()
        self._learn_capacity(t, soc, dc)
        pts = list(h)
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
        batt_avg = slope * 36.0 * self.capacity_wh                                  # W, + charging
        e_dc = sum((b[0] - a[0]) * (a[2] + b[2]) / 2 for a, b in zip(pts, pts[1:]))
        dc_avg = e_dc / span_t
        pv_avg = dc_avg + batt_avg
        if pv_avg < max(30.0, 0.08 * abs(dc_avg)):  # no meaningful solar: all DC is battery
            return -dc, 0.0
        pv = max(0.0, pv_avg)
        return pv - dc, pv

    def _learn_capacity(self, t, soc, dc):
        hour = dt.datetime.fromtimestamp(t).hour
        if not (hour >= 22 or hour < 4) or dc < 150:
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
                new = cap if not self.learned else 0.7 * self.capacity_wh + 0.3 * cap
                self.capacity_wh, self.learned = round(new), True
                log.info("battery capacity learned: %.0f Wh this window -> using %.0f Wh", cap, new)
                if self.on_learned:
                    self.on_learned(self.capacity_wh)
            self._learn = {"t": t, "soc0": soc, "wh": 0.0}


@dataclass
class FlowConfig:
    meter_roles: dict = field(default_factory=dict)  # serial -> role
    production_separate: bool = False                 # production meter = extra PV not behind this inverter
    meter_sign: int = 1                               # -1 flips the grid meter (--meter-invert)


def _first(*vals):
    return next((v for v in vals if v), None)


def compute_flow(t, inv, meters, batts, cfg: FlowConfig, estimator: BatteryEstimator) -> dict:
    """Combine one poll's readings into the power flow, energy counters and electrical detail.

    Mutates ``meters`` (adds role/auto_role) and ``batts`` (fills estimated power). Returns a dict with
    ``sample`` (what gets logged), ``counters`` (lifetime Wh) and the bits the snapshot needs."""
    for m in meters:
        m["auto_role"] = auto_role(m["option"])
        m["role"] = cfg.meter_roles.get(m["serial"], m["auto_role"])
    by_role = lambda r: next((m for m in meters if m["role"] == r), None)  # noqa: E731
    grid_meter, prod_meter, cons_meter = by_role("grid"), by_role("production"), by_role("consumption")

    grid = grid_meter["power"] * cfg.meter_sign if grid_meter and grid_meter["power"] is not None else None
    prod_sign = -1 if prod_meter and (prod_meter["import_wh"] or 0) > (prod_meter["export_wh"] or 0) else 1
    production = prod_meter["power"] * prod_sign if prod_meter and prod_meter["power"] is not None else None
    # CT orientation varies: production is whichever counter grows
    prod_meter_wh = max(prod_meter["export_wh"] or 0, prod_meter["import_wh"] or 0) if prod_meter else None
    separate = bool(cfg.production_separate and production is not None)
    soe = (sum(b["soe"] or 0 for b in batts) / len(batts)) if batts else None

    ac = inv["ac_power"] or 0.0
    if inv["status_code"] in (2, 1):  # sleeping/off - scaled leftovers are meaningless
        ac = max(ac, 0.0)
    dc = inv["dc_power"] if inv["dc_power"] is not None else ac
    estimated = bool(batts) and all(b["power"] is None for b in batts)
    if estimated:
        batt_power, pv = estimator.estimate(t, soe, dc)
        for b in batts:
            b["power"], b["power_estimated"] = batt_power, True
    else:
        batt_power = sum(b["power"] or 0 for b in batts) if batts else None
        pv = max(0.0, dc + (batt_power or 0.0))
    if inv["status_code"] == 2 and not batts:
        pv = 0.0
    if separate and pv is not None:  # an additional PV system's output joins the house bus outside this inverter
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
        "exported_wh": grid_meter["export_wh"] if grid_meter else None,
        "imported_wh": grid_meter["import_wh"] if grid_meter else None,
        "charged_wh": _sum_or_none(b.get("lifetime_charged_wh") for b in batts),
        "discharged_wh": _sum_or_none(b.get("lifetime_discharged_wh") for b in batts),
    }
    if cfg.meter_sign < 0 and grid_meter:
        counters["exported_wh"], counters["imported_wh"] = counters["imported_wh"], counters["exported_wh"]

    def volts(*v):  # first plausible voltage (phase-to-neutral if wired, else line-to-line)
        return next((x for x in v if x is not None and x > 50), None)

    sample = {
        "t": t, "pv": pv, "load": load, "grid": grid, "battery": batt_power, "soe": soe, "ac_power": ac,
        "dc_power": inv["dc_power"], "ac_va": inv["ac_va"], "ac_var": inv["ac_var"], "ac_pf": inv["ac_pf"],
        "ac_freq": inv["ac_frequency"],
        "ac_voltage": volts(inv["ac_voltage_an"], inv["ac_voltage_ab"]),
        "dc_voltage": inv["dc_voltage"], "temp": inv["heatsink_temp"],
        "grid_voltage": volts(grid_meter["voltage_ln"], grid_meter["voltage_ll"]) if grid_meter else None,
        "grid_freq": grid_meter["frequency"] if grid_meter else None,
        "grid_pf": grid_meter["pf"] if grid_meter else None,
        "grid_var": grid_meter["var"] if grid_meter else None,
        **counters,
    }
    return {
        "sample": sample, "counters": {**counters, "produced_meter_wh": prod_meter_wh},
        "production": production, "separate": separate, "estimated": estimated,
        "grid_meter": grid_meter, "prod_meter": prod_meter,
    }
