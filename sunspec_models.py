"""SunSpec IEEE 1547-2018 DER models (701-713): definitions + generic decoder/encoder.

Definitions transcribed from the official SunSpec model JSON (github.com/sunspec/models).
Layout rule: a group's own points come first, then its nested groups in order; a group with
a `count` repeats that many times (count may be a number or the name of a top-level point).
All multi-register values are big-endian (SunSpec standard).
"""
from __future__ import annotations

import re
import struct
from dataclasses import dataclass, field

SIZES = {"uint16": 1, "int16": 1, "enum16": 1, "bitfield16": 1, "sunssf": 1, "pad": 1,
         "uint32": 2, "int32": 2, "enum32": 2, "bitfield32": 2, "acc32": 2,
         "uint64": 4, "int64": 4, "acc64": 4}
NOT_IMPL = {"uint16": 0xFFFF, "enum16": 0xFFFF, "bitfield16": 0xFFFF, "int16": 0x8000, "sunssf": 0x8000,
            "uint32": 0xFFFFFFFF, "enum32": 0xFFFFFFFF, "bitfield32": 0xFFFFFFFF, "int32": 0x80000000,
            "uint64": 0xFFFFFFFFFFFFFFFF, "int64": 0x8000000000000000}
SIGNED = {"int16": 16, "sunssf": 16, "int32": 32, "int64": 64}


@dataclass
class P:
    name: str
    type: str
    label: str
    units: str | None = None
    sf: str | None = None
    rw: bool = False
    sym: dict | None = None      # value -> name (enum) or bit -> name (bitfield)
    size: int | None = None      # strings only

    @property
    def n(self):
        return self.size or SIZES[self.type]


@dataclass
class G:
    name: str
    points: list
    groups: list = field(default_factory=list)
    count: int | str | None = None   # None = appears once


ED = {0: "DISABLED", 1: "ENABLED"}
RSLT = {0: "IN_PROGRESS", 1: "COMPLETED", 2: "FAILED"}
RO = {0: "RW", 1: "R"}
EXT = {0: "OVER_EXCITED", 1: "UNDER_EXCITED"}


def _hdr():
    return [P("ID", "uint16", "Model ID"), P("L", "uint16", "Model length")]


def _curve_top(sf_names):
    return _hdr() + [
        P("Ena", "enum16", "Enable", rw=True, sym=ED),
        P("AdptCrvReq", "uint16", "Adopt curve request", rw=True),
        P("AdptCrvRslt", "enum16", "Adopt curve result", sym=RSLT),
        P("NPt", "uint16", "Points per curve"),
        P("NCrv", "uint16", "Number of curves"),
        P("RvrtTms", "uint32", "Reversion timeout", "Secs", rw=True),
        P("RvrtRem", "uint32", "Reversion time remaining", "Secs"),
        P("RvrtCrv", "uint16", "Reversion curve", rw=True),
    ] + [P(n, "sunssf", n) for n in sf_names]


def _trip_model(name, axis, axis_type, axis_units, axis_sf):
    def pts(rw=True):
        return G("Pt", [P(axis, axis_type, axis, axis_units, axis_sf, rw=rw),
                        P("Tms", "uint32", "Time", "Secs", "Tms_SF", rw=rw)], count="NPt")
    return G(name, _hdr() + [
        P("Ena", "enum16", "Enable", rw=True, sym=ED),
        P("AdptCrvReq", "uint16", "Adopt curve request", rw=True),
        P("AdptCrvRslt", "enum16", "Adopt curve result", sym=RSLT),
        P("NPt", "uint16", "Points per curve"),
        P("NCrvSet", "uint16", "Number of curve sets"),
        P(axis_sf, "sunssf", axis_sf), P("Tms_SF", "sunssf", "Tms_SF"),
    ], [G("Crv", [P("ReadOnly", "enum16", "Read only", sym=RO)], [
        G("MustTrip", [P("ActPt", "uint16", "Active points", rw=True)], [pts()]),
        G("MayTrip", [P("ActPt", "uint16", "Active points", rw=True)], [pts()]),
        G("MomCess", [P("ActPt", "uint16", "Active points", rw=True)], [pts()]),
    ], count="NCrvSet")])


def _phase(n, ll):
    return [P(f"WL{n}", "int16", f"Watts L{n}", "W", "W_SF"), P(f"VAL{n}", "int16", f"VA L{n}", "VA", "VA_SF"),
            P(f"VarL{n}", "int16", f"Var L{n}", "Var", "Var_SF"), P(f"PFL{n}", "int16", f"PF L{n}", None, "PF_SF"),
            P(f"AL{n}", "int16", f"Amps L{n}", "A", "A_SF"), P(f"V{ll}", "uint16", f"Voltage {ll}", "V", "V_SF"),
            P(f"VL{n}", "uint16", f"Voltage L{n}-N", "V", "V_SF"),
            P(f"TotWhInjL{n}", "uint64", f"Energy injected L{n}", "Wh", "TotWh_SF"),
            P(f"TotWhAbsL{n}", "uint64", f"Energy absorbed L{n}", "Wh", "TotWh_SF"),
            P(f"TotVarhInjL{n}", "uint64", f"Var-hours injected L{n}", "Varh", "TotVarh_SF"),
            P(f"TotVarhAbsL{n}", "uint64", f"Var-hours absorbed L{n}", "Varh", "TotVarh_SF")]


MODELS: dict[int, G] = {
    701: G("DERMeasureAC", _hdr() + [
        P("ACType", "enum16", "AC wiring type", sym={0: "SINGLE_PHASE", 1: "SPLIT_PHASE", 2: "THREE_PHASE"}),
        P("St", "enum16", "Operating state", sym={0: "OFF", 1: "ON"}),
        P("InvSt", "enum16", "Inverter state", sym={0: "OFF", 1: "SLEEPING", 2: "STARTING", 3: "RUNNING",
                                                     4: "THROTTLED", 5: "SHUTTING_DOWN", 6: "FAULT", 7: "STANDBY"}),
        P("ConnSt", "enum16", "Grid connection state", sym={0: "DISCONNECTED", 1: "CONNECTED"}),
        P("Alrm", "bitfield32", "Active alarms", sym={
            0: "GROUND_FAULT", 1: "DC_OVER_VOLT", 2: "AC_DISCONNECT", 3: "DC_DISCONNECT", 4: "GRID_DISCONNECT",
            5: "CABINET_OPEN", 6: "MANUAL_SHUTDOWN", 7: "OVER_TEMP", 8: "OVER_FREQUENCY", 9: "UNDER_FREQUENCY",
            10: "AC_OVER_VOLT", 11: "AC_UNDER_VOLT", 12: "BLOWN_STRING_FUSE", 13: "UNDER_TEMP", 14: "MEMORY_LOSS",
            15: "HW_TEST_FAILURE", 16: "MANUFACTURER_ALRM"}),
        P("DERMode", "bitfield32", "DER operating mode", sym={0: "GRID_FOLLOWING", 1: "GRID_FORMING", 2: "PV_CLIPPED"}),
        P("W", "int16", "Active power", "W", "W_SF"), P("VA", "int16", "Apparent power", "VA", "VA_SF"),
        P("Var", "int16", "Reactive power", "Var", "Var_SF"), P("PF", "int16", "Power factor", None, "PF_SF"),
        P("A", "int16", "Total AC current", "A", "A_SF"), P("LLV", "uint16", "Voltage L-L", "V", "V_SF"),
        P("LNV", "uint16", "Voltage L-N", "V", "V_SF"), P("Hz", "uint32", "Frequency", "Hz", "Hz_SF"),
        P("TotWhInj", "uint64", "Total energy injected", "Wh", "TotWh_SF"),
        P("TotWhAbs", "uint64", "Total energy absorbed", "Wh", "TotWh_SF"),
        P("TotVarhInj", "uint64", "Total var-hours injected", "Varh", "TotVarh_SF"),
        P("TotVarhAbs", "uint64", "Total var-hours absorbed", "Varh", "TotVarh_SF"),
        P("TmpAmb", "int16", "Ambient temperature", "C", "Tmp_SF"),
        P("TmpCab", "int16", "Cabinet temperature", "C", "Tmp_SF"),
        P("TmpSnk", "int16", "Heat-sink temperature", "C", "Tmp_SF"),
        P("TmpTrns", "int16", "Transformer temperature", "C", "Tmp_SF"),
        P("TmpSw", "int16", "Switch (IGBT/MOSFET) temperature", "C", "Tmp_SF"),
        P("TmpOt", "int16", "Other temperature", "C", "Tmp_SF"),
    ] + _phase(1, "L1L2") + _phase(2, "L2L3") + _phase(3, "L3L1") + [
        P("ThrotPct", "uint16", "Throttling", "Pct"),
        P("ThrotSrc", "bitfield32", "Throttle source", sym={
            0: "MAX_W", 1: "FIXED_W", 2: "FIXED_VAR", 3: "FIXED_PF", 4: "VOLT_VAR", 5: "FREQ_WATT",
            6: "DYN_REACT_CURR", 7: "LVRT", 8: "HVRT", 9: "WATT_VAR", 10: "VOLT_WATT", 11: "SCHEDULED",
            12: "LFRT", 13: "HFRT", 14: "DERATED"}),
    ] + [P(n, "sunssf", n) for n in ("A_SF", "V_SF", "Hz_SF", "W_SF", "PF_SF", "VA_SF", "Var_SF",
                                       "TotWh_SF", "TotVarh_SF", "Tmp_SF")] + [
        P("MnAlrmInfo", "string", "Manufacturer alarm info", size=32),
    ]),

    702: G("DERCapacity", _hdr() + [
        P("WMaxRtg", "uint16", "Active power max rating", "W", "W_SF"),
        P("WOvrExtRtg", "uint16", "Active power rating (over-excited)", "W", "W_SF"),
        P("WOvrExtRtgPF", "uint16", "Over-excited PF rating", None, "PF_SF"),
        P("WUndExtRtg", "uint16", "Active power rating (under-excited)", "W", "W_SF"),
        P("WUndExtRtgPF", "uint16", "Under-excited PF rating", None, "PF_SF"),
        P("VAMaxRtg", "uint16", "Apparent power max rating", "VA", "VA_SF"),
        P("VarMaxInjRtg", "uint16", "Reactive power injected rating", "Var", "Var_SF"),
        P("VarMaxAbsRtg", "uint16", "Reactive power absorbed rating", "Var", "Var_SF"),
        P("WChaRteMaxRtg", "uint16", "Charge rate max rating", "W", "W_SF"),
        P("WDisChaRteMaxRtg", "uint16", "Discharge rate max rating", "W", "W_SF"),
        P("VAChaRteMaxRtg", "uint16", "Charge rate max VA rating", "VA", "VA_SF"),
        P("VADisChaRteMaxRtg", "uint16", "Discharge rate max VA rating", "VA", "VA_SF"),
        P("VNomRtg", "uint16", "AC voltage nominal rating", "V", "V_SF"),
        P("VMaxRtg", "uint16", "AC voltage max rating", "V", "V_SF"),
        P("VMinRtg", "uint16", "AC voltage min rating", "V", "V_SF"),
        P("AMaxRtg", "uint16", "AC current max rating", "A", "A_SF"),
        P("PFOvrExtRtg", "uint16", "PF over-excited rating", None, "PF_SF"),
        P("PFUndExtRtg", "uint16", "PF under-excited rating", None, "PF_SF"),
        P("ReactSusceptRtg", "uint16", "Reactive susceptance", "S", "S_SF"),
        P("NorOpCatRtg", "enum16", "Normal operating category", sym={0: "CAT_A", 1: "CAT_B"}),
        P("AbnOpCatRtg", "enum16", "Abnormal operating category", sym={0: "CAT_1", 1: "CAT_2", 2: "CAT_3"}),
        P("CtrlModes", "bitfield32", "Supported control modes", sym={
            0: "MAX_W", 1: "FIXED_W", 2: "FIXED_VAR", 3: "FIXED_PF", 4: "VOLT_VAR", 5: "FREQ_WATT",
            6: "DYN_REACT_CURR", 7: "LV_TRIP", 8: "HV_TRIP", 9: "WATT_VAR", 10: "VOLT_WATT", 11: "SCHEDULED",
            12: "LF_TRIP", 13: "HF_TRIP"}),
        P("IntIslandCatRtg", "bitfield16", "Intentional island categories (rating)", sym={
            0: "UNCATEGORIZED", 1: "INT_ISL_CAPABLE", 2: "BLACK_START_CAPABLE", 3: "ISOCH_CAPABLE"}),
        P("WMax", "uint16", "Active power max setting", "W", "W_SF", rw=True),
        P("WMaxOvrExt", "uint16", "Active power setting (over-excited)", "W", "W_SF", rw=True),
        P("WOvrExtPF", "uint16", "Over-excited PF setting", None, "PF_SF", rw=True),
        P("WMaxUndExt", "uint16", "Active power setting (under-excited)", "W", "W_SF", rw=True),
        P("WUndExtPF", "uint16", "Under-excited PF setting", None, "PF_SF", rw=True),
        P("VAMax", "uint16", "Apparent power max setting", "VA", "VA_SF", rw=True),
        P("VarMaxInj", "uint16", "Reactive power injected setting", "Var", "Var_SF", rw=True),
        P("VarMaxAbs", "uint16", "Reactive power absorbed setting", "Var", "Var_SF", rw=True),
        P("WChaRteMax", "uint16", "Charge rate max setting", "W", "W_SF", rw=True),
        P("WDisChaRteMax", "uint16", "Discharge rate max setting", "W", "W_SF", rw=True),
        P("VAChaRteMax", "uint16", "Charge rate max VA setting", "VA", "VA_SF", rw=True),
        P("VADisChaRteMax", "uint16", "Discharge rate max VA setting", "VA", "VA_SF", rw=True),
        P("VNom", "uint16", "Nominal AC voltage setting", "V", "V_SF", rw=True),
        P("VMax", "uint16", "AC voltage max setting", "V", "V_SF", rw=True),
        P("VMin", "uint16", "AC voltage min setting", "V", "V_SF", rw=True),
        P("AMax", "uint16", "AC current max setting", "A", "A_SF", rw=True),
        P("PFOvrExt", "uint16", "PF over-excited setting", None, "PF_SF", rw=True),
        P("PFUndExt", "uint16", "PF under-excited setting", None, "PF_SF", rw=True),
        P("IntIslandCat", "bitfield16", "Intentional island categories", rw=True, sym={
            0: "UNCATEGORIZED", 1: "INT_ISL_CAPABLE", 2: "BLACK_START_CAPABLE", 3: "ISOCH_CAPABLE"}),
    ] + [P(n, "sunssf", n) for n in ("W_SF", "PF_SF", "VA_SF", "Var_SF", "V_SF", "A_SF", "S_SF")]),

    703: G("DEREnterService", _hdr() + [
        P("ES", "enum16", "Permit enter service", rw=True, sym=ED),
        P("ESVHi", "uint16", "Enter service voltage high", "VNomPct", "V_SF", rw=True),
        P("ESVLo", "uint16", "Enter service voltage low", "VNomPct", "V_SF", rw=True),
        P("ESHzHi", "uint32", "Enter service frequency high", "Hz", "Hz_SF", rw=True),
        P("ESHzLo", "uint32", "Enter service frequency low", "Hz", "Hz_SF", rw=True),
        P("ESDlyTms", "uint32", "Enter service delay", "Secs", rw=True),
        P("ESRndTms", "uint32", "Enter service random delay", "Secs", rw=True),
        P("ESRmpTms", "uint32", "Enter service ramp time", "Secs", rw=True),
        P("ESDlyRemTms", "uint32", "Enter service delay remaining", "Secs"),
        P("V_SF", "sunssf", "V_SF"), P("Hz_SF", "sunssf", "Hz_SF"),
    ]),

    704: G("DERCtlAC", _hdr() + [
        P("PFWInjEna", "enum16", "Fixed power factor enable (injecting)", rw=True, sym=ED),
        P("PFWInjEnaRvrt", "enum16", "PF reversion enable (injecting)", rw=True, sym=ED),
        P("PFWInjRvrtTms", "uint32", "PF reversion time (injecting)", "Secs", rw=True),
        P("PFWInjRvrtRem", "uint32", "PF reversion time remaining (injecting)", "Secs"),
        P("PFWAbsEna", "enum16", "Fixed power factor enable (absorbing)", rw=True, sym=ED),
        P("PFWAbsEnaRvrt", "enum16", "PF reversion enable (absorbing)", rw=True, sym=ED),
        P("PFWAbsRvrtTms", "uint32", "PF reversion time (absorbing)", "Secs", rw=True),
        P("PFWAbsRvrtRem", "uint32", "PF reversion time remaining (absorbing)", "Secs"),
        P("WMaxLimPctEna", "enum16", "Active power limit enable", rw=True, sym=ED),
        P("WMaxLimPct", "uint16", "Active power limit", "Pct", "WMaxLimPct_SF", rw=True),
        P("WMaxLimPctRvrt", "uint16", "Active power limit (reversion value)", "Pct", "WMaxLimPct_SF", rw=True),
        P("WMaxLimPctEnaRvrt", "enum16", "Active power limit reversion enable", rw=True, sym=ED),
        P("WMaxLimPctRvrtTms", "uint32", "Active power limit reversion time", "Secs", rw=True),
        P("WMaxLimPctRvrtRem", "uint32", "Active power limit reversion time remaining", "Secs"),
        P("WSetEna", "enum16", "Active power setpoint enable", rw=True, sym=ED),
        P("WSetMod", "enum16", "Active power setpoint mode", rw=True, sym={0: "W_MAX_PCT", 1: "WATTS"}),
        P("WSet", "int32", "Active power setpoint", "W", "WSet_SF", rw=True),
        P("WSetRvrt", "int32", "Active power setpoint (reversion)", "W", "WSet_SF", rw=True),
        P("WSetPct", "int16", "Active power setpoint", "Pct", "WSetPct_SF", rw=True),
        P("WSetPctRvrt", "int16", "Active power setpoint % (reversion)", "Pct", "WSetPct_SF", rw=True),
        P("WSetEnaRvrt", "enum16", "Active power setpoint reversion enable", rw=True, sym=ED),
        P("WSetRvrtTms", "uint32", "Active power setpoint reversion time", "Secs", rw=True),
        P("WSetRvrtRem", "uint32", "Active power setpoint reversion remaining", "Secs"),
        P("VarSetEna", "enum16", "Reactive power setpoint enable", rw=True, sym=ED),
        P("VarSetMod", "enum16", "Reactive power setpoint mode", rw=True, sym={
            0: "W_MAX_PCT", 1: "VAR_MAX_PCT", 2: "VAR_AVAIL_PCT", 3: "VA_MAX_PCT", 4: "VARS"}),
        P("VarSetPri", "enum16", "Reactive power priority", rw=True, sym={0: "ACTIVE", 1: "REACTIVE", 2: "VENDOR"}),
        P("VarSet", "int32", "Reactive power setpoint", "Var", "VarSet_SF", rw=True),
        P("VarSetRvrt", "int32", "Reactive power setpoint (reversion)", "Var", "VarSet_SF", rw=True),
        P("VarSetPct", "int16", "Reactive power setpoint", "Pct", "VarSetPct_SF", rw=True),
        P("VarSetPctRvrt", "int16", "Reactive power setpoint % (reversion)", "Pct", "VarSetPct_SF", rw=True),
        P("VarSetEnaRvrt", "enum16", "Reactive power reversion enable", rw=True, sym=ED),
        P("VarSetRvrtTms", "uint32", "Reactive power reversion time", "Secs", rw=True),
        P("VarSetRvrtRem", "uint32", "Reactive power reversion remaining", "Secs"),
        P("WRmp", "uint16", "Normal ramp rate", "%Max/Sec", rw=True),
        P("WRmpRef", "enum16", "Ramp rate reference", rw=True, sym={0: "A_MAX", 1: "W_MAX"}),
        P("VarRmp", "uint16", "Reactive power ramp rate", "%Max/Sec", rw=True),
        P("AntiIslEna", "enum16", "Anti-islanding enable", rw=True, sym=ED),
    ] + [P(n, "sunssf", n) for n in ("PF_SF", "WMaxLimPct_SF", "WSet_SF", "WSetPct_SF", "VarSet_SF",
                                       "VarSetPct_SF")],
        [G(g, [P("PF", "uint16", "Power factor", None, "PF_SF", rw=True),
               P("Ext", "enum16", "Excitation", rw=True, sym=EXT)])
         for g in ("PFWInj", "PFWInjRvrt", "PFWAbs", "PFWAbsRvrt")]),

    705: G("DERVoltVar", _curve_top(("V_SF", "DeptRef_SF", "RspTms_SF")), [G("Crv", [
        P("ActPt", "uint16", "Active points", rw=True),
        P("DeptRef", "enum16", "Dependent reference", rw=True, sym={0: "W_MAX_PCT", 1: "VAR_MAX_PCT",
                                                                     2: "VAR_AVAL_PCT", 3: "VA_MAX_PCT"}),
        P("Pri", "enum16", "Priority", rw=True, sym={0: "ACTIVE", 1: "REACTIVE", 2: "VENDOR"}),
        P("VRef", "uint16", "Reference voltage", "VNomPct", "V_SF", rw=True),
        P("VRefAuto", "uint16", "Auto reference voltage", "VNomPct", "V_SF"),
        P("VRefAutoEna", "enum16", "Auto reference voltage enable", rw=True, sym=ED),
        P("VRefAutoTms", "uint16", "Auto reference voltage time", "Secs", rw=True),
        P("RspTms", "uint32", "Response time", "Secs", "RspTms_SF", rw=True),
        P("ReadOnly", "enum16", "Read only", sym=RO),
    ], [G("Pt", [P("V", "uint16", "V", "VNomPct", "V_SF", rw=True),
                 P("Var", "int16", "Var", "DeptRef", "DeptRef_SF", rw=True)], count="NPt")], count="NCrv")]),

    706: G("DERVoltWatt", _curve_top(("V_SF", "DeptRef_SF", "RspTms_SF")), [G("Crv", [
        P("ActPt", "uint16", "Active points", rw=True),
        P("DeptRef", "enum16", "Dependent reference", rw=True, sym={0: "W_MAX_PCT", 1: "W_AVAL_PCT"}),
        P("RspTms", "uint32", "Response time", "Secs", "RspTms_SF", rw=True),
        P("ReadOnly", "enum16", "Read only", sym=RO),
    ], [G("Pt", [P("V", "uint16", "V", "VNomPct", "V_SF", rw=True),
                 P("W", "int16", "W", "DeptRef", "DeptRef_SF", rw=True)], count="NPt")], count="NCrv")]),

    707: _trip_model("DERTripLV", "V", "uint16", "VNomPct", "V_SF"),
    708: _trip_model("DERTripHV", "V", "uint16", "VNomPct", "V_SF"),
    709: _trip_model("DERTripLF", "Hz", "uint32", "Hz", "Hz_SF"),
    710: _trip_model("DERTripHF", "Hz", "uint32", "Hz", "Hz_SF"),

    711: G("DERFreqDroop", _hdr() + [
        P("Ena", "enum16", "Enable", rw=True, sym=ED),
        P("AdptCtlReq", "uint16", "Adopt control request", rw=True),
        P("AdptCtlRslt", "enum16", "Adopt control result", sym=RSLT),
        P("NCtl", "uint16", "Number of controls"),
        P("RvrtTms", "uint32", "Reversion timeout", "Secs", rw=True),
        P("RvrtRem", "uint32", "Reversion time remaining", "Secs"),
        P("RvrtCtl", "uint16", "Reversion control", rw=True),
        P("Db_SF", "sunssf", "Db_SF"), P("K_SF", "sunssf", "K_SF"), P("RspTms_SF", "sunssf", "RspTms_SF"),
    ], [G("Ctl", [
        P("DbOf", "uint32", "Over-frequency deadband", "Hz", "Db_SF", rw=True),
        P("DbUf", "uint32", "Under-frequency deadband", "Hz", "Db_SF", rw=True),
        P("KOf", "uint16", "Over-frequency droop factor", None, "K_SF", rw=True),
        P("KUf", "uint16", "Under-frequency droop factor", None, "K_SF", rw=True),
        P("RspTms", "uint32", "Open-loop response time", "Secs", "RspTms_SF", rw=True),
        P("PMin", "int16", "Minimum active power", "Pct", rw=True),
        P("ReadOnly", "enum16", "Read only", sym=RO),
    ], count="NCtl")]),

    712: G("DERWattVar", _hdr() + [
        P("Ena", "enum16", "Enable", rw=True, sym=ED),
        P("AdptCrvReq", "uint16", "Adopt curve request", rw=True),
        P("AdptCrvRslt", "enum16", "Adopt curve result", sym=RSLT),
        P("NPt", "uint16", "Points per curve"),
        P("NCrv", "uint16", "Number of curves"),
        P("RvrtTms", "uint32", "Reversion timeout", "Secs", rw=True),
        P("RvrtRem", "uint32", "Reversion time remaining", "Secs"),
        P("RvrtCrv", "uint16", "Reversion curve", rw=True),
        P("W_SF", "sunssf", "W_SF"), P("DeptRef_SF", "sunssf", "DeptRef_SF"),
    ], [G("Crv", [
        P("ActPt", "uint16", "Active points", rw=True),
        P("DeptRef", "enum16", "Dependent reference", rw=True, sym={0: "W_MAX_PCT", 1: "VAR_MAX_PCT",
                                                                     2: "VAR_AVAL_PCT", 3: "VA_MAX_PCT"}),
        P("Pri", "enum16", "Priority", rw=True, sym={0: "ACTIVE", 1: "REACTIVE"}),
        P("ReadOnly", "enum16", "Read only", sym=RO),
    ], [G("Pt", [P("W", "int16", "W", "WMaxPct", "W_SF", rw=True),
                 P("Var", "int16", "Var", "VarPct", "DeptRef_SF", rw=True)], count="NPt")], count="NCrv")]),

    713: G("DERStorageCapacity", _hdr() + [
        P("WHRtg", "uint16", "Energy rating", "WH", "WH_SF"),
        P("WHAvail", "uint16", "Energy available", "WH", "WH_SF"),
        P("SoC", "uint16", "State of charge", "Pct", "Pct_SF"),
        P("SoH", "uint16", "State of health", "Pct", "Pct_SF"),
        P("Sta", "enum16", "Storage status", sym={0: "OK", 1: "WARNING", 2: "ERROR"}),
        P("WH_SF", "sunssf", "WH_SF"), P("Pct_SF", "sunssf", "Pct_SF"),
    ]),
}

MODEL_TITLES = {
    701: "DER status", 702: "Ratings & capacity", 703: "Enter service (reconnect)", 704: "DER controls",
    705: "Volt-VAr", 706: "Volt-Watt", 707: "Low-voltage trip", 708: "High-voltage trip",
    709: "Low-frequency trip", 710: "High-frequency trip", 711: "Frequency droop (freq-watt)",
    712: "Watt-VAr", 713: "Storage capacity",
}
# Model 701 is mostly live measurements (shown on the other tabs) - Current settings only shows these
SHOW_ONLY = {701: {"ACType", "St", "InvSt", "ConnSt", "Alrm", "DERMode", "ThrotPct", "ThrotSrc", "MnAlrmInfo"}}


# --------------------------------------------------------------------------- layout / decode
@dataclass
class Item:
    path: str        # e.g. "Crv[1].Pt[3].V"
    p: P
    off: int         # register offset from the model's ID register
    raw: int | str | None


def _raw(p: P, regs):
    if p.type == "string":
        b = b"".join(struct.pack(">H", r) for r in regs)
        return b.split(b"\x00", 1)[0].decode("ascii", "replace").strip()
    v = 0
    for r in regs:
        v = (v << 16) | r
    return v


def layout(mdef: G, regs: list[int]) -> tuple[list[Item], dict, int]:
    """Walk a model's registers (regs[0] = ID). Returns (items, top-level raw values, registers used)."""
    items, top = [], {}

    def walk(g: G, off: int, prefix: str, is_top: bool) -> int:
        for p in g.points:
            chunk = regs[off:off + p.n]
            if len(chunk) < p.n:
                raise ValueError(f"model data too short at {prefix}{p.name}")
            raw = _raw(p, chunk)
            items.append(Item(prefix + p.name, p, off, raw))
            if is_top:
                top[p.name] = raw
            off += p.n
        for sub in g.groups:
            if sub.count is None:
                off = walk(sub, off, f"{prefix}{sub.name}.", False)
            else:
                cnt = sub.count if isinstance(sub.count, int) else top.get(sub.count, 0)
                if cnt in (None, 0xFFFF) or cnt > 50:
                    cnt = 0
                for i in range(cnt):
                    off = walk(sub, off, f"{prefix}{sub.name}[{i + 1}].", False)
        return off

    used = walk(mdef, 0, "", True)
    return items, top, used


def sf_value(top: dict, sf_name: str | None):
    if not sf_name:
        return 0
    raw = top.get(sf_name)
    if raw is None or raw == 0x8000:
        return None
    return raw - 0x10000 if raw & 0x8000 else raw


def value(item: Item, top: dict):
    """Scaled engineering value, symbol name(s), string, or None if not implemented."""
    p, raw = item.p, item.raw
    if p.type == "string":
        return raw or None
    if p.type in NOT_IMPL and raw == NOT_IMPL[p.type]:
        return None
    if p.type.startswith("enum"):
        return p.sym.get(raw, f"UNKNOWN_{raw}") if p.sym else raw
    if p.type.startswith("bitfield"):
        if p.sym:
            return [p.sym.get(b, f"BIT{b}") for b in range(32) if raw >> b & 1]
        return raw
    bits = SIGNED.get(p.type)
    if bits and raw >> (bits - 1) & 1:
        raw -= 1 << bits
    if p.type == "sunssf":
        return raw
    sf = sf_value(top, p.sf) if p.sf else 0
    if sf is None:
        return None
    v = raw * 10 ** sf
    return round(v, max(0, -sf)) if sf < 0 else v


def encode(item: Item, top: dict, eng_value) -> list[int]:
    """Engineering value -> register words for this point (inverse of value())."""
    p = item.p
    if p.type.startswith("enum") or p.type.startswith("bitfield"):
        raw = int(eng_value)
    else:
        sf = sf_value(top, p.sf) if p.sf else 0
        if sf is None:
            raise ValueError(f"{item.path}: scale factor {p.sf} not implemented by the inverter")
        raw = int(round(float(eng_value) / 10 ** sf))
    n = p.n
    bits = 16 * n
    lo, hi = (-(1 << (bits - 1)), (1 << (bits - 1)) - 1) if p.type in SIGNED else (0, (1 << bits) - 1)
    if not lo <= raw <= hi:
        raise ValueError(f"{item.path}: {eng_value} does not fit in {p.type}")
    raw &= (1 << bits) - 1
    return [(raw >> (16 * (n - 1 - i))) & 0xFFFF for i in range(n)]


UNIT_TXT = {"Pct": "%", "VNomPct": "% of Vnom", "WMaxPct": "% of Wmax", "VarPct": "% of var", "Secs": "s",
            "Var": "var", "Varh": "varh", "WH": "Wh", "C": "°C", "%Max/Sec": "%/s", "DeptRef": "%"}


KEEP_UPPER = {"PF", "LV", "HV", "LF", "HF", "VA", "AC", "DC", "IGBT", "HW", "MAX", "W", "B", "A", "R", "RW"}


def human(name: str) -> str:
    """'CAT_B' -> 'Cat B', 'W_MAX_PCT' -> 'W max %', 'FIXED_PF' -> 'Fixed PF'."""
    if not (name.isupper() or "_" in name):
        return name
    words = name.split("_")
    out = []
    for i, w in enumerate(words):
        if w == "PCT":
            out.append("%")
        elif w in KEEP_UPPER and not (w == "MAX" and i > 0):
            out.append(w if w != "MAX" else "Max")
        else:
            out.append(w.capitalize() if i == 0 else w.lower())
    return " ".join(out)


def fmt(item: Item, top: dict) -> str:
    v = value(item, top)
    if v is None:
        return "not implemented"
    if isinstance(v, list):  # unnamed bits (BIT14…) are reserved - leave them out
        return ", ".join(human(x) for x in v if not re.fullmatch(r"BIT\d+", x)) or "none"
    if isinstance(v, str):
        return human(v) if item.p.type.startswith("enum") else v
    u = UNIT_TXT.get(item.p.units, item.p.units or "")
    if isinstance(v, float) and v.is_integer():
        v = int(v)
    return f"{v} {u}".strip()


GROUP_TXT = {"Crv": "Curve", "Ctl": "Control", "MustTrip": "Must trip", "MayTrip": "May trip",
             "MomCess": "Momentary cessation", "PFWInj": "PF (injecting)", "PFWInjRvrt": "PF reversion (injecting)",
             "PFWAbs": "PF (absorbing)", "PFWAbsRvrt": "PF reversion (absorbing)"}


def path_label(path: str, label: str) -> str:
    parts = path.split(".")[:-1]
    pre = []
    for part in parts:
        m = re.match(r"(\w+)\[(\d+)\]$", part)
        pre.append(f"{GROUP_TXT.get(m[1], m[1])} {m[2]}" if m else GROUP_TXT.get(part, part))
    return " · ".join(pre + [label])


# points that share a label in the same model: tell them apart by unit
UNIT_LABEL = {"WSet": "Active power setpoint (W)", "WSetPct": "Active power setpoint (%)",
              "VarSet": "Reactive power setpoint (var)", "VarSetPct": "Reactive power setpoint (%)"}

# protocol bookkeeping rather than settings: hidden in the summary view
HOUSEKEEPING = re.compile(r"^(AdptCrvReq|AdptCrvRslt|AdptCtlReq|AdptCtlRslt|NPt|NCrv|NCrvSet|NCtl|ReadOnly|ActPt"
                          r"|RvrtTms|RvrtRem|RvrtCrv|RvrtCtl|.*Rvrt.*)$")


def display_rows(did: int, items: list[Item], top: dict, base_addr: int):
    """Rows for the Current settings tab. Curve points are folded into one row per curve."""
    rows, curves = [], {}
    only = SHOW_ONLY.get(did)
    for it in items:
        if it.path in ("ID", "L") or it.p.type == "sunssf":
            continue
        if only and it.path not in only:
            continue
        m = re.match(r"(.*)Pt\[(\d+)\]\.(\w+)$", it.path)
        if m:
            curves.setdefault(m[1], {}).setdefault(int(m[2]), []).append(it)
            continue
        raw = it.raw if isinstance(it.raw, int) else None
        words = None
        if raw is not None:
            words = [(raw >> (16 * (it.p.n - 1 - i))) & 0xFFFF for i in range(it.p.n)]
        label, val = UNIT_LABEL.get(it.path, it.p.label), fmt(it, top)
        v = value(it, top)
        if it.path in ("WSet", "WSetPct") and isinstance(v, (int, float)) and v < 0:
            val = "not set"  # SolarEdge's placeholder until a setpoint is written
        rows.append({"label": path_label(it.path, label), "value": val,
                     "addr": base_addr + it.off, "raw": words, "key": None, "path": it.path, "rw": it.p.rw,
                     "group": path_label(it.path, "")[:-3] if "." in it.path else "", "field": label,
                     "implemented": value(it, top) is not None,
                     "housekeeping": bool(HOUSEKEEPING.match(it.path.split(".")[-1]))})
    # one row per curve: "(92 % of Vnom → 30 %), (…)" limited to the active point count
    for prefix, pts in curves.items():
        act = next((value(i, top) for i in items if i.path == prefix + "ActPt"), None)
        n = act if isinstance(act, int) and 0 < act <= len(pts) else len(pts)
        txt = "; ".join("(" + " → ".join(fmt(i, top) for i in pts[k]) + ")" for k in sorted(pts)[:n])
        first = pts[min(pts)][0]
        cols = [{"label": i.p.label, "unit": UNIT_TXT.get(i.p.units, i.p.units or "")} for i in pts[min(pts)]]
        grid = [[value(i, top) for i in pts[k]] for k in sorted(pts)[:n]]
        rows.append({"label": path_label(prefix + "x", "Curve points"), "value": txt or "—",
                     "addr": base_addr + first.off, "raw": None, "key": None, "path": prefix + "Pt", "rw": True,
                     "group": path_label(prefix + "x", "")[:-3], "field": "Curve points",
                     "implemented": any(v is not None for r in grid for v in r), "housekeeping": False,
                     "curve": {"cols": cols, "points": grid}})
    # a curve / control set that is not in use: no active points, or nothing but zeros
    groups = {}
    for r in rows:
        if r["group"]:
            groups.setdefault(r["group"], []).append(r)
    unused = set()
    for g, rs in groups.items():
        act = next((r for r in rs if r["path"].endswith("ActPt")), None)
        if act is not None:
            if act["value"] == "0":
                unused.add(g)
            continue
        nums = [r for r in rs if r["implemented"] and not r["housekeeping"] and "curve" not in r]
        if nums and all(re.fullmatch(r"0(\s.*)?", r["value"]) for r in nums):
            unused.add(g)
    for g in list(groups):  # "Curve 2" is unused when every sub-group under it is
        subs = [h for h in groups if h.startswith(g + " · ")]
        if subs and all(h in unused for h in subs):
            unused.add(g)
    for r in rows:
        r["unused"] = any(r["group"] == g or r["group"].startswith(g + " · ") for g in unused) if r["group"] else False
    # keep each curve's points row right after that curve's settings, groups in definition order
    grp = lambda path: re.sub(r"\.?[^.]*$", "", path)  # noqa: E731
    first_seen = {}
    for it in items:
        first_seen.setdefault(grp(it.path), len(first_seen))
    order = {r["path"]: i for i, r in enumerate(rows)}
    rows.sort(key=lambda r: (first_seen.get(grp(r["path"]), 999), order[r["path"]]))
    return rows
