"""SolarEdge Modbus/TCP (SunSpec) reader + writer built on pymodbus 3.x.

Register map follows SolarEdge's "SunSpec Implementation Technical Note" and the
storage/power-control extensions (0xE000 / 0xE100 / 0xF000 blocks).

Word order:
  * SunSpec block (40000+)       -> big-endian words (acc32 = hi word first)
  * SolarEdge proprietary blocks -> little-endian words (float32/uint32/uint64 = lo word first)
"""
from __future__ import annotations

import math
import struct
import threading
import time

from pymodbus.client import ModbusTcpClient
from pymodbus.exceptions import ModbusException

from . import sunspec_models as ss

# --------------------------------------------------------------------------- maps
INVERTER_STATUS = {
    1: "Off", 2: "Sleeping (night)", 3: "Waking up", 4: "Producing (MPPT)",
    5: "Throttled", 6: "Shutting down", 7: "Fault", 8: "Standby / maintenance",
}
BATTERY_STATUS = {
    0: "Off", 1: "Standby", 2: "Initializing", 3: "Charging", 4: "Discharging",
    5: "Fault", 6: "Preserve charge", 7: "Idle", 10: "Power saving",
}
INVERTER_TYPE = {101: "Single phase", 102: "Split phase", 103: "Three phase"}
METER_TYPE = {201: "Single phase", 202: "Split phase", 203: "Three phase (wye)", 204: "Three phase (delta)"}

EXPORT_CONTROL_MODE = {0: "Disabled", 1: "Direct export limitation", 2: "Indirect export limitation",
                       4: "Production limitation"}
EXPORT_LIMIT_MODE = {0: "Total (all phases)", 1: "Per phase"}
STORAGE_CONTROL_MODE = {0: "Disabled", 1: "Maximize self-consumption", 2: "Time of use (profile)",
                        3: "Backup only", 4: "Remote control"}
AC_CHARGE_POLICY = {0: "Disabled", 1: "Always allowed", 2: "Fixed energy limit", 3: "Percent of production"}
STORAGE_CMD_MODE = {0: "Off", 1: "Charge from excess PV only", 2: "Charge from PV first",
                    3: "Charge from PV and AC", 4: "Maximize export", 5: "Discharge to minimize import",
                    7: "Maximize self-consumption"}

UNSUPPORTED = ("the inverter did not answer registers {blk}. These SolarEdge-specific registers are "
               "not exposed over Modbus TCP on this inverter/firmware")
REACTIVE_POWER_MODE = {0: "Fixed CosPhi", 1: "Fixed Q", 2: "CosPhi(P)", 3: "Q(U) + Q(P)", 4: "RRCR"}

# --------------------------------------------------------------------------- writable settings
# key -> definition.  type: u16 | u32 | f32 (all little-endian words in these blocks)
SETTINGS = {
    # Export / site limit
    "export_control_mode": dict(addr=0xE000, type="u16", label="Export control mode",
                                group="Export limitation", options=EXPORT_CONTROL_MODE),
    "export_limit_mode": dict(addr=0xE001, type="u16", label="Export limit mode",
                              group="Export limitation", options=EXPORT_LIMIT_MODE),
    "export_site_limit": dict(addr=0xE002, type="f32", label="Site export limit", unit="W",
                              group="Export limitation", min=0, max=1_000_000),
    # Storage
    "storage_control_mode": dict(addr=0xE004, type="u16", label="Storage control mode",
                                 group="Battery storage", options=STORAGE_CONTROL_MODE),
    "storage_ac_charge_policy": dict(addr=0xE005, type="u16", label="AC (grid) charge policy",
                                     group="Battery storage", options=AC_CHARGE_POLICY),
    "storage_ac_charge_limit": dict(addr=0xE006, type="f32", label="AC charge limit",
                                    unit="kWh or %", group="Battery storage", min=0, max=1_000_000),
    "storage_backup_reserve": dict(addr=0xE008, type="f32", label="Backup reserve", unit="%",
                                   group="Battery storage", min=0, max=100),
    "storage_default_mode": dict(addr=0xE00A, type="u16", label="Remote-control default mode",
                                 group="Battery remote control", options=STORAGE_CMD_MODE,
                                 help="Mode the battery falls back to when the command timeout expires. "
                                      "Requires storage control mode = Remote control."),
    "storage_cmd_timeout": dict(addr=0xE00B, type="u32", label="Remote command timeout", unit="s",
                                group="Battery remote control", min=0, max=86400),
    "storage_cmd_mode": dict(addr=0xE00D, type="u16", label="Remote command mode",
                             group="Battery remote control", options=STORAGE_CMD_MODE),
    "storage_charge_limit": dict(addr=0xE00E, type="f32", label="Remote charge limit", unit="W",
                                 group="Battery remote control", min=0, max=100_000),
    "storage_discharge_limit": dict(addr=0xE010, type="f32", label="Remote discharge limit", unit="W",
                                    group="Battery remote control", min=0, max=100_000),
    # Power control
    "active_power_limit": dict(addr=0xF001, type="u16", label="Active power limit", unit="%",
                               group="Inverter power control", min=0, max=100,
                               help="Caps inverter AC output as % of nameplate. 100 = no limit."),
}

# SunSpec IEEE 1547 controls offered in the Settings tab: (model, point path, group, min, max, help).
# Only points the inverter actually implements are shown. Grid-protection curves (705-712) and the
# enter-service thresholds are deliberately read-only: they come from the utility grid profile.
SS_WRITABLE = [
    (704, "WSetEna", "Active power setpoint (SunSpec 704)", None, None,
     "Enables the active power setpoint below. Disabled = inverter produces normally."),
    (704, "WSetMod", "Active power setpoint (SunSpec 704)", None, None,
     "Whether the setpoint is a % of max power or an absolute value in watts."),
    (704, "WSetPct", "Active power setpoint (SunSpec 704)", 0, 100, "Used when mode is W max %."),
    (704, "WSet", "Active power setpoint (SunSpec 704)", 0, 100_000, "Used when mode is Watts."),
    (704, "WMaxLimPctEna", "Active power limit (SunSpec 704)", None, None, "Caps output at the limit % below."),
    (704, "WMaxLimPct", "Active power limit (SunSpec 704)", 0, 100, "Maximum output as % of rated power."),
    (704, "PFWInjEna", "Power factor (SunSpec 704)", None, None, "Fixed power factor while exporting."),
    (704, "PFWInj.PF", "Power factor (SunSpec 704)", 0.8, 1.0, "Fixed power factor value."),
    (704, "PFWInj.Ext", "Power factor (SunSpec 704)", None, None, "Over-excited = supplies vars, under = absorbs."),
    (704, "VarSetEna", "Reactive power (SunSpec 704)", None, None, "Enables the reactive power setpoint."),
    (704, "VarSetMod", "Reactive power (SunSpec 704)", None, None, "Units of the reactive power setpoint."),
    (704, "VarSetPct", "Reactive power (SunSpec 704)", -100, 100, "Reactive power setpoint in %."),
    (704, "VarSet", "Reactive power (SunSpec 704)", -100_000, 100_000, "Reactive power setpoint in var."),
    (703, "ES", "Enter service (SunSpec 703)", None, None,
     "Permit the inverter to connect to the grid. DISABLED stops production until re-enabled."),
]

NOT_IMPL_S16 = 0x8000
NOT_IMPL_U16 = 0xFFFF


# --------------------------------------------------------------------------- decode helpers
def _s16(v):
    return v - 0x10000 if v & 0x8000 else v


def _str(regs):
    b = b"".join(struct.pack(">H", r) for r in regs)
    return b.split(b"\x00", 1)[0].decode("ascii", "replace").strip()


def _acc32(regs, i):  # big-endian words
    return (regs[i] << 16) | regs[i + 1]


def _u32le(regs, i):
    return (regs[i + 1] << 16) | regs[i]


def _small32(regs, i):
    """32-bit value expected to be small (enums/timeouts): tolerate either word order."""
    lo, hi = regs[i], regs[i + 1]
    return hi if lo == 0 and hi != 0 else (hi << 16) | lo


def _u64le(regs, i):
    return regs[i] | (regs[i + 1] << 16) | (regs[i + 2] << 32) | (regs[i + 3] << 48)


def _f32le(regs, i):
    v = struct.unpack(">f", struct.pack(">HH", regs[i + 1], regs[i]))[0]
    if math.isnan(v) or math.isinf(v) or abs(v) > 1e12:
        return None
    return v


def _scaled(raw, sf, signed=True):
    """Apply a SunSpec scale factor; returns None for 'not implemented' sentinels."""
    if sf == NOT_IMPL_S16:
        return None
    if signed:
        if raw == NOT_IMPL_S16:
            return None
        raw = _s16(raw)
    elif raw == NOT_IMPL_U16:
        return None
    return round(raw * 10 ** _s16(sf), 6)


def _enc_u16(v):
    return [int(v) & 0xFFFF]


def _enc_u32le(v):
    v = int(v) & 0xFFFFFFFF
    return [v & 0xFFFF, v >> 16]


def _enc_f32le(v):
    hi, lo = struct.unpack(">HH", struct.pack(">f", float(v)))
    return [lo, hi]


# --------------------------------------------------------------------------- client
class ModbusError(Exception):
    pass


class SolarEdge:
    INVERTER_BASE = 40000
    METER_BASES = (40121, 40295, 40469)
    BATTERY_BASES = (0xE100, 0xE200)

    def __init__(self, host, port=1502, unit=1, timeout=5.0):  # 5 s: room for TCP resends on lossy Wi-Fi
        self.host, self.port, self.unit = host, port, unit
        # no retries: SolarEdge stays silent on unimplemented registers, so a retry only doubles the wait
        self.client = ModbusTcpClient(host, port=port, timeout=timeout, retries=0)
        self.lock = threading.RLock()
        self._present_meters = None   # discovered once
        self._present_batteries = None
        self._models = None            # SunSpec model chain: {model id: (address of ID register, length)}
        self._ss_defs = {}             # SunSpec writable setting definitions, built from what the inverter implements
        # None = not tried yet, True = answers, False = inverter stays silent (don't wait on it every poll)
        self._controls_ok = None
        self._powerctl_ok = None

    # ---- low level
    def _ensure(self):
        if not self.client.connected and not self.client.connect():
            raise ModbusError(f"cannot connect to {self.host}:{self.port}")

    def read(self, addr, count):
        with self.lock:
            self._ensure()
            try:
                rr = self.client.read_holding_registers(addr, count=count, device_id=self.unit)
            except ModbusException as e:
                # SolarEdge stays silent for registers it doesn't implement; drop the socket so a late
                # reply can't be mistaken for the answer to the next request
                self.client.close()
                raise ModbusError(f"inverter did not respond to register {addr:#06x} ({count} regs)") from e
            if rr.isError():
                raise ModbusError(f"read {addr:#06x} ({count} regs) rejected: {rr}")
            return list(rr.registers)

    def write(self, addr, values):
        with self.lock:
            self._ensure()
            try:
                wr = self.client.write_registers(addr, values, device_id=self.unit)
            except ModbusException as e:
                self.client.close()
                raise ModbusError(f"inverter did not respond to write at {addr:#06x}") from e
            if wr.isError():
                raise ModbusError(f"write {addr:#06x}={values} rejected: {wr}")

    def close(self):
        with self.lock:
            self.client.close()

    # ---- inverter
    def read_inverter(self):
        r = self.read(self.INVERTER_BASE, 109)  # 40000..40108
        if r[0] != 0x5375 or r[1] != 0x6E53:
            raise ModbusError("SunSpec header 'SunS' not found at 40000 - wrong unit id/port?")
        o = lambda a: a - self.INVERTER_BASE  # noqa: E731
        sf = lambda a: r[o(a)]  # noqa: E731
        did = r[o(40069)]
        isf, vsf = sf(40075), sf(40082)
        energy_sf = r[o(40095)]
        wh = _acc32(r, o(40093))
        status = r[o(40107)]
        return {
            "manufacturer": _str(r[o(40004):o(40020)]),
            "model": _str(r[o(40020):o(40036)]),
            "version": _str(r[o(40044):o(40052)]),
            "serial": _str(r[o(40052):o(40068)]),
            "type": INVERTER_TYPE.get(did, f"DID {did}"),
            "phases": 3 if did == 103 else (2 if did == 102 else 1),
            "ac_current": _scaled(r[o(40071)], isf, False),
            "ac_current_a": _scaled(r[o(40072)], isf, False),
            "ac_current_b": _scaled(r[o(40073)], isf, False),
            "ac_current_c": _scaled(r[o(40074)], isf, False),
            "ac_voltage_ab": _scaled(r[o(40076)], vsf, False),
            "ac_voltage_bc": _scaled(r[o(40077)], vsf, False),
            "ac_voltage_ca": _scaled(r[o(40078)], vsf, False),
            "ac_voltage_an": _scaled(r[o(40079)], vsf, False),
            "ac_voltage_bn": _scaled(r[o(40080)], vsf, False),
            "ac_voltage_cn": _scaled(r[o(40081)], vsf, False),
            "ac_power": _scaled(r[o(40083)], sf(40084)),
            "ac_frequency": _scaled(r[o(40085)], sf(40086), False),
            "ac_va": _scaled(r[o(40087)], sf(40088)),
            "ac_var": _scaled(r[o(40089)], sf(40090)),
            "ac_pf": _scaled(r[o(40091)], sf(40092)),
            "lifetime_wh": wh * 10 ** _s16(energy_sf) if wh else None,
            "dc_current": _scaled(r[o(40096)], sf(40097), False),
            "dc_voltage": _scaled(r[o(40098)], sf(40099), False),
            "dc_power": _scaled(r[o(40100)], sf(40101)),
            "heatsink_temp": _scaled(r[o(40103)], sf(40106)),
            "status_code": status,
            "status": INVERTER_STATUS.get(status, f"Unknown ({status})"),
            "vendor_status": r[o(40108)],
        }

    # ---- meters
    def _read_meter(self, base):
        r = self.read(base, 122)
        if r[0] != 1 or r[67] not in METER_TYPE:
            return None
        isf, vsf, wsf = r[73], r[82], r[89]
        vasf, varsf, pfsf, esf = r[94], r[99], r[104], r[121]
        e = lambda i: (_acc32(r, i) * 10 ** _s16(esf)) if esf != NOT_IMPL_S16 else None  # noqa: E731
        m = {
            "manufacturer": _str(r[2:18]), "model": _str(r[18:34]), "option": _str(r[34:42]),
            "version": _str(r[42:50]), "serial": _str(r[50:66]),
            "type": METER_TYPE[r[67]], "device_address": r[66],
            "current": _scaled(r[69], isf),
            "voltage_ln": _scaled(r[74], vsf), "voltage_ll": _scaled(r[78], vsf),
            "frequency": _scaled(r[83], r[84]),
            "power": _scaled(r[85], wsf), "va": _scaled(r[90], vasf),
            "var": _scaled(r[95], varsf), "pf": _scaled(r[100], pfsf),
            "export_wh": e(105), "import_wh": e(113),
            "phases": [],
        }
        for p in range(3):
            m["phases"].append({
                "current": _scaled(r[70 + p], isf),
                "voltage_ln": _scaled(r[75 + p], vsf),
                "voltage_ll": _scaled(r[79 + p], vsf),
                "power": _scaled(r[86 + p], wsf),
                "va": _scaled(r[91 + p], vasf),
                "var": _scaled(r[96 + p], varsf),
                "pf": _scaled(r[101 + p], pfsf),
                "export_wh": e(107 + 2 * p), "import_wh": e(115 + 2 * p),
            })
        # SolarEdge exposes every meter as SunSpec 203 (3-phase wye); describe what is actually wired
        live = [ph["voltage_ln"] for ph in m["phases"] if ph["voltage_ln"] and ph["voltage_ln"] > 50]
        m["sunspec_type"] = m["type"]
        if len(live) == 1:
            m["type"] = f"Single phase ({live[0]:.0f} V)"
            if not m["voltage_ll"]:
                m["voltage_ll"] = live[0] if live[0] > 200 else None  # a 240 V meter sits across both legs
        elif len(live) == 2 and max(live) < 160:
            m["type"] = "Split phase (120/240 V)"
            if not m["voltage_ll"]:
                m["voltage_ll"] = round(sum(live), 2)
        if live and not m["voltage_ln"]:
            m["voltage_ln"] = round(sum(live) / len(live), 2)
        return m

    def read_meters(self):
        if self._present_meters is None:
            found = []
            for b in self.METER_BASES:
                try:
                    if self._read_meter(b):
                        found.append(b)
                except ModbusError:
                    pass
            self._present_meters = found
        out = []
        for b in self._present_meters:
            m = self._read_meter(b)
            if m:
                m["index"] = self.METER_BASES.index(b) + 1
                out.append(m)
        return out

    # ---- batteries
    def _read_battery(self, base):
        a = self.read(base, 76)
        if not _str(a[0:16]) and not _str(a[48:64]):
            return None
        rated = _f32le(a, 66)
        if not rated:
            return None
        b = self.read(base + 108, 30)
        status = _u32le(b, 26)
        return {
            "manufacturer": _str(a[0:16]), "model": _str(a[16:32]),
            "firmware": _str(a[32:48]), "serial": _str(a[48:64]),
            "rated_wh": rated,
            "device_id": a[64],
            "max_charge_w": _f32le(a, 68), "max_discharge_w": _f32le(a, 70),
            "max_charge_peak_w": _f32le(a, 72), "max_discharge_peak_w": _f32le(a, 74),
            "temp_avg": _f32le(b, 0), "temp_max": _f32le(b, 2),
            "voltage": _f32le(b, 4), "current": _f32le(b, 6), "power": _f32le(b, 8),
            "lifetime_discharged_wh": _u64le(b, 10), "lifetime_charged_wh": _u64le(b, 14),
            "max_energy_wh": _f32le(b, 18), "available_wh": _f32le(b, 20),
            "soh": _f32le(b, 22), "soe": _f32le(b, 24),
            "status_code": status, "status": BATTERY_STATUS.get(status, f"Unknown ({status})"),
        }

    def read_batteries(self):
        if self._present_batteries is None:
            found = []
            for base in self.BATTERY_BASES:
                try:
                    if self._read_battery(base):
                        found.append(base)
                except ModbusError as e:
                    if "did not respond" in str(e):
                        break  # whole battery register space is silent - no point probing battery 2
            self._present_batteries = found
        out = []
        for base in self._present_batteries:
            bt = self._read_battery(base)
            if bt:
                bt["index"] = self.BATTERY_BASES.index(base) + 1
                out.append(bt)
        if not out:
            bt = self._read_battery_713()
            if bt:
                out.append(bt)
        return out

    def _read_battery_713(self):
        """Fallback when the SolarEdge battery block (0xE100) is silent: SunSpec model 713 (storage capacity).
        Usually only state of charge is implemented - power is estimated by the dashboard from the SoC trend."""
        try:
            if 713 not in self.sunspec_models():
                return None
            items, top, _ = self.read_model(713)
        except ModbusError:
            return None
        v = {it.path: ss.value(it, top) for it in items}
        if v.get("SoC") is None:
            return None
        sta = v.get("Sta")
        return {
            "index": 1, "source": "sunspec713",
            "manufacturer": "", "model": "Battery (SunSpec 713 - limited data)", "firmware": "", "serial": "",
            "device_id": None, "rated_wh": v.get("WHRtg"), "available_wh": v.get("WHAvail"), "max_energy_wh": None,
            "soe": v["SoC"], "soh": v.get("SoH"),
            "max_charge_w": None, "max_discharge_w": None, "max_charge_peak_w": None, "max_discharge_peak_w": None,
            "temp_avg": None, "temp_max": None, "voltage": None, "current": None,
            "power": None, "power_estimated": False,
            "lifetime_charged_wh": None, "lifetime_discharged_wh": None,
            "status_code": None, "status": ss.human(sta) if isinstance(sta, str) else "Unknown",
        }

    # ---- settings
    # ---- SunSpec model chain (IEEE 1547 models 701-713 live after the meters)
    def read_long(self, addr, count):
        out = []
        while count > 0:
            n = min(count, 120)
            out += self.read(addr, n)
            addr += n
            count -= n
        return out

    def sunspec_models(self):
        """Walk the SunSpec chain from 40002 once; returns {model id: (addr, length)} (first instance)."""
        if self._models is None:
            found, addr = {}, 40002
            for _ in range(64):
                did, ln = self.read(addr, 2)
                if did in (0xFFFF, 0) or ln == 0xFFFF:
                    break
                found.setdefault(did, (addr, ln))
                addr += 2 + ln
            self._models = found
        return self._models

    def read_model(self, did):
        addr, ln = self.sunspec_models()[did]
        regs = self.read_long(addr, ln + 2)
        items, top, used = ss.layout(ss.MODELS[did], regs)
        if used != ln + 2:
            raise ModbusError(f"SunSpec model {did}: decoded {used} registers but inverter reports {ln + 2}")
        return items, top, addr

    def _ss_settings(self):
        """Current values of the curated SunSpec writable settings (and refresh their definitions)."""
        vals, defs = {}, {}
        models = self.sunspec_models()
        for did in sorted({m for m, *_ in SS_WRITABLE}):
            if did not in models or did not in ss.MODELS:
                continue
            items, top, base = self.read_model(did)
            by_path = {it.path: it for it in items}
            for m, path, group, lo, hi, help_ in SS_WRITABLE:
                it = by_path.get(path) if m == did else None
                if it is None:
                    continue
                v = ss.value(it, top)
                if v is None:  # not implemented on this inverter
                    continue
                key = f"ss:{did}:{path}"
                d = {"addr": base + it.off, "type": it.p.type, "label": ss.path_label(path, it.p.label),
                     "group": group, "help": help_, "sunspec": did}
                if it.p.sym and it.p.type.startswith("enum"):
                    d["options"] = {k: ss.human(n) for k, n in it.p.sym.items()}
                    vals[key] = it.raw
                else:
                    d.update(min=lo, max=hi, unit=ss.UNIT_TXT.get(it.p.units, it.p.units or ""))
                    vals[key] = v
                defs[key] = d
        self._ss_defs = defs
        return vals

    def setting_defs(self):
        return {**SETTINGS, **self._ss_defs}

    def read_settings(self):
        vals = {}
        try:
            vals.update(self._ss_settings())
        except ModbusError:
            pass
        if self._controls_ok is not False:
            try:
                r = self.read(0xE000, 18)
                self._controls_ok = True
                for k, d in SETTINGS.items():
                    i = d["addr"] - 0xE000
                    if 0 <= i < 18:
                        vals[k] = {"u16": lambda: r[i], "u32": lambda: _u32le(r, i),
                                   "f32": lambda: _f32le(r, i)}[d["type"]]()
            except ModbusError:
                self._controls_ok = False  # inverter doesn't expose the block
        if self._powerctl_ok is not False:
            try:
                vals["active_power_limit"] = self.read(0xF001, 1)[0]
                self._powerctl_ok = True
            except ModbusError:
                self._powerctl_ok = False
        return vals

    def _write_sunspec(self, key, value):
        _, did, path = key.split(":", 2)
        did = int(did)
        d = self._ss_defs.get(key)
        if d is None:
            raise ValueError(f"{key} is not available on this inverter")
        if "options" in d:
            if int(value) not in d["options"]:
                raise ValueError(f"{d['label']}: {value} is not one of {list(d['options'])}")
        elif not (d["min"] <= float(value) <= d["max"]):
            raise ValueError(f"{d['label']}: {value} outside {d['min']}..{d['max']}")
        items, top, base = self.read_model(did)
        it = next(i for i in items if i.path == path)
        self.write(base + it.off, ss.encode(it, top, value))
        time.sleep(0.5)
        return self._ss_settings().get(key)

    def write_setting(self, key, value):
        if key.startswith("ss:"):
            return self._write_sunspec(key, value)
        d = SETTINGS.get(key)
        if d is None:
            raise ValueError(f"unknown setting {key!r}")
        value = float(value)
        if "options" in d:
            if int(value) not in d["options"]:
                raise ValueError(f"{key}: {value} not one of {list(d['options'])}")
        else:
            if not (d["min"] <= value <= d["max"]):
                raise ValueError(f"{key}: {value} outside {d['min']}..{d['max']}")
        enc = {"u16": _enc_u16, "u32": _enc_u32le, "f32": _enc_f32le}[d["type"]](value)
        self.write(d["addr"], enc)
        time.sleep(0.3)
        return self.read_settings().get(key)

    # ---- full configuration snapshot (read-only view of everything readable)
    def read_all_settings(self):
        """Read every known configuration register. Returns a list of sections:
        {title, rows: [{label, value, addr, raw, key}], error}. A block the inverter
        doesn't implement yields a section with `error` instead of failing the whole read."""
        sections = []

        def row(label, value, addr=None, raw=None, key=None):
            return {"label": label, "value": value, "addr": addr, "raw": raw, "key": key}

        def enum(v, table):
            return f"{table.get(v, 'Unknown')} ({v})"

        def num(v, unit="", nd=2):
            if v is None:
                return "not set / not supported"
            v = round(v, nd)
            v = int(v) if float(v).is_integer() else v
            return f"{v} {unit}".strip()

        def section(title, fn):
            try:
                sections.append({"title": title, "rows": fn(), "error": None})
            except (ModbusError, IndexError, struct.error) as e:
                sections.append({"title": title, "rows": [], "error": str(e)})

        def identity():
            r = self.read(40000, 72)
            return [
                row("Manufacturer", _str(r[4:20]), 40004),
                row("Model", _str(r[20:36]), 40020),
                row("Firmware version", _str(r[44:52]), 40044),
                row("Serial number", _str(r[52:68]), 40052),
                row("Modbus device address", str(r[68]), 40068, [r[68]]),
                row("SunSpec inverter model", enum(r[69], INVERTER_TYPE), 40069, [r[69]]),
                row("Dashboard connection", f"{self.host}:{self.port}, unit id {self.unit}"),
            ]
        section("Inverter", identity)

        e000_cache = {}

        def e000_regs():
            if "r" not in e000_cache:
                if self._controls_ok is False:
                    raise ModbusError(UNSUPPORTED.format(blk="0xE000–0xE011"))
                try:
                    e000_cache["r"] = self.read(0xE000, 18)
                    self._controls_ok = True
                except ModbusError:
                    self._controls_ok = False
                    raise ModbusError(UNSUPPORTED.format(blk="0xE000–0xE011"))
            return e000_cache["r"]

        def e000(title, lo, hi):
            def fn():
                r = e000_regs()
                out = []
                for k, d in SETTINGS.items():
                    a = d["addr"]
                    if not (lo <= a <= hi):
                        continue
                    i = a - 0xE000
                    n = 1 if d["type"] == "u16" else 2
                    raw = r[i:i + n]
                    if d["type"] == "u16":
                        v = enum(r[i], d["options"]) if "options" in d else num(r[i], d.get("unit", ""))
                    elif d["type"] == "u32":
                        v = num(_u32le(r, i), d.get("unit", ""))
                    else:
                        v = num(_f32le(r, i), d.get("unit", ""))
                    out.append(row(d["label"], v, a, raw, k))
                return out
            return fn
        section("Export limitation", e000("Export limitation", 0xE000, 0xE003))
        section("Battery storage control", e000("Battery storage control", 0xE004, 0xE009))
        section("Battery remote control", e000("Battery remote control", 0xE00A, 0xE011))

        def power_control():
            out = []
            if self._powerctl_ok is False:
                raise ModbusError(UNSUPPORTED.format(blk="0xF001–0xF142"))
            try:
                r = self.read(0xF001, 5)
                self._powerctl_ok = True
            except ModbusError:
                self._powerctl_ok = False
                raise ModbusError(UNSUPPORTED.format(blk="0xF001–0xF142"))
            out.append(row("Active power limit", f"{r[0]} %", 0xF001, r[0:1], "active_power_limit"))
            out.append(row("CosPhi setpoint", num(_f32le(r, 1), "", 3), 0xF002, r[1:3]))
            out.append(row("Reactive power (Q) setpoint", num(_f32le(r, 3), "", 3), 0xF004, r[3:5]))
            for addr, label, decode in (
                (0xF102, "Reactive power mode", lambda rr: enum(_small32(rr, 0), REACTIVE_POWER_MODE)),
                (0xF104, "Reactive power response time", lambda rr: num(_small32(rr, 0), "ms")),
                (0xF142, "Advanced power control", lambda rr: enum(_small32(rr, 0), {0: "Disabled", 1: "Enabled"})),
            ):
                try:
                    rr = self.read(addr, 2)
                    out.append(row(label, decode(rr), addr, rr))
                except ModbusError:
                    out.append(row(label, "not supported by this inverter", addr))
            return out
        section("Inverter power control", power_control)

        for m in self.read_meters():
            section(f"Meter {m['index']}", lambda m=m: [
                row("Manufacturer", m["manufacturer"]), row("Model", m["model"]),
                row("Function (reported)", m["option"] or "—"), row("Firmware", m["version"]),
                row("Serial number", m["serial"]), row("Modbus address", str(m["device_address"])),
                row("Type", m["type"]),
            ])
        for b in self.read_batteries():
            section(f"Battery {b['index']}", lambda b=b: [
                row("Manufacturer", b["manufacturer"]), row("Model", b["model"]),
                row("Firmware", b["firmware"]), row("Serial number", b["serial"]),
                row("Device id", str(b["device_id"])),
                row("Rated energy", num(b["rated_wh"], "Wh", 0)),
                row("Max charge power (continuous)", num(b["max_charge_w"], "W", 0)),
                row("Max discharge power (continuous)", num(b["max_discharge_w"], "W", 0)),
                row("Max charge power (peak)", num(b["max_charge_peak_w"], "W", 0)),
                row("Max discharge power (peak)", num(b["max_discharge_peak_w"], "W", 0)),
            ])
        try:
            models = self.sunspec_models()
        except ModbusError as e:
            models = {}
            sections.append({"title": "SunSpec IEEE 1547 models", "rows": [], "error": str(e)})
        for did in sorted(m for m in models if m in ss.MODELS):
            title = f"{ss.MODEL_TITLES[did]} (SunSpec {did})"
            try:
                items, top, base = self.read_model(did)
                rows = ss.display_rows(did, items, top, base)
                for r in rows:
                    k = f"ss:{did}:{r['path']}"
                    if k in self._ss_defs:
                        r["key"] = k
                sections.append({"title": title, "rows": rows, "error": None, "sunspec": did})
            except (ModbusError, ValueError) as e:
                sections.append({"title": title, "rows": [], "error": str(e), "sunspec": did})

        # the four SolarEdge-proprietary sections fail together on inverters that don't expose them
        prop = ("Export limitation", "Battery storage control", "Battery remote control", "Inverter power control")
        failed = [s for s in sections if s["title"] in prop and s["error"]]
        if len(failed) == len(prop):
            first = sections.index(failed[0])
            sections = [s for s in sections if s not in failed]
            sections.insert(first, {"title": "SolarEdge control registers (export limit / storage / power control)",
                                    "rows": [], "error": UNSUPPORTED.format(blk="0xE000–0xE011 and 0xF001–0xF142")
                                    + ". Use the SunSpec 704 controls below instead.", "note": True})
        return sections

    def rediscover(self):
        self._present_meters = self._present_batteries = None
        self._models = None
        self._controls_ok = self._powerctl_ok = None
