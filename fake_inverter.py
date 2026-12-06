#!/usr/bin/env python3
"""Fake SolarEdge inverter (3-phase + grid meter + battery) on Modbus TCP for testing the GUI.

    python3 fake_inverter.py --port 15020
    python3 app.py --inverter 127.0.0.1 --port 15020
"""
import argparse
import math
import random
import struct
import threading
import time

import socketserver


def s16(v):
    return int(v) & 0xFFFF


def text(s, n):
    b = s.encode().ljust(n * 2, b"\x00")[: n * 2]
    return list(struct.unpack(f">{n}H", b))


def f32le(v):
    hi, lo = struct.unpack(">HH", struct.pack(">f", v))
    return [lo, hi]


def u64le(v):
    return [(v >> (16 * i)) & 0xFFFF for i in range(4)]


class Sim:
    def __init__(self, block):
        self.b = block
        self.inv_wh = 23_456_789
        self.exp_wh = 9_876_543
        self.imp_wh = 4_321_000
        self.chg_wh = 3_000_000
        self.dis_wh = 2_800_000
        self.soe = 55.0
        self._static()

    def set(self, addr, vals):
        vals = vals if isinstance(vals, list) else [vals]
        with LOCK:
            self.b[addr:addr + len(vals)] = [int(v) & 0xFFFF for v in vals]

    def get(self, addr, n=1):
        with LOCK:
            return self.b[addr:addr + n]

    def _static(self):
        self.set(40000, [0x5375, 0x6E53, 1, 65])
        self.set(40004, text("SolarEdge", 16))
        self.set(40020, text("SE10K-RWS48BEN4", 16))
        self.set(40044, text("0004.0019.0036", 8))
        self.set(40052, text("7E1234AB", 16))
        self.set(40068, [1, 103, 50])
        # meter 1 = production (inverter AC output), meter 2 = grid export/import, meter 3 absent
        for m, opt, sn, addr in ((40121, "Production", "606587188", 2), (40295, "Export+Import", "606568395", 3)):
            self.set(m, [1, 65])
            self.set(m + 2, text("WattNode", 16))
            self.set(m + 18, text("WNC-3Y-400-MB", 16))
            self.set(m + 34, text(opt, 8))
            self.set(m + 42, text("31", 8))
            self.set(m + 50, text(sn, 16))
            self.set(m + 66, [addr, 203, 105])
        self.set(40469, [0, 0])
        self.prod_wh = 21_000_000
        # battery 1
        b = 0xE100
        self.set(b, text("LG", 16))
        self.set(b + 16, text("48V RESU 10H Prime", 16))
        self.set(b + 32, text("DCDC 1.2.3", 16))
        self.set(b + 48, text("BAT987654", 16))
        self.set(b + 64, [1, 0] + f32le(9600) + f32le(5000) + f32le(5000) + f32le(7000) + f32le(7000))
        # controls
        self.set(0xE000, [1, 0] + f32le(5000) + [1, 1] + f32le(0) + f32le(20) + [7] + [3600, 0] + [7]
                 + f32le(5000) + f32le(5000))
        self.set(0xF001, [100])

    def tick(self, dt):
        t = time.time()
        # compressed day: a full sun cycle every 10 minutes
        sun = FIXED_SUN if FIXED_SUN is not None else max(0.0, math.sin((t % 600) / 600 * 2 * math.pi))
        pv = 9000 * sun * random.uniform(0.92, 1.0)
        limit = self.get(0xF001)[0] / 100
        load = 900 + 600 * random.random() + (2500 if (t // 45) % 4 == 0 else 0)
        surplus = pv - load
        batt = max(-5000, min(5000, surplus))  # +charge / -discharge
        if self.soe >= 100 and batt > 0 or self.soe <= 20 and batt < 0:
            batt = 0
        self.soe = max(0, min(100, self.soe + batt * dt / 3600 / 9600 * 100))
        dc = pv - batt
        ac = min(dc * 0.97, 10000 * limit)
        grid = ac - load  # + export
        self.inv_wh += max(ac, 0) * dt / 3600
        if grid > 0:
            self.exp_wh += grid * dt / 3600
        else:
            self.imp_wh += -grid * dt / 3600
        if batt > 0:
            self.chg_wh += int(batt * dt / 3600)
        else:
            self.dis_wh += int(-batt * dt / 3600)

        status = 4 if ac > 5 else 2
        v = [230 + random.uniform(-2, 2) for _ in range(3)]
        ia = ac / 3 / 230
        wh = int(self.inv_wh)
        self.set(40071, [s16(ia * 300), s16(ia * 100), s16(ia * 100), s16(ia * 100), s16(-2),
                         s16(v[0] * 1.732 * 10), s16(v[1] * 1.732 * 10), s16(v[2] * 1.732 * 10),
                         s16(v[0] * 10), s16(v[1] * 10), s16(v[2] * 10), s16(-1),
                         s16(ac), 0, s16(50.0 * 100 + random.randint(-3, 3)), s16(-2),
                         s16(ac * 1.01), 0, s16(-120), 0, s16(9950 if ac > 0 else 0), s16(-4),
                         wh >> 16, wh & 0xFFFF, 0,
                         s16(dc / 380 * 1000 if dc > 0 else 0), s16(-3), s16(3800 if dc > 0 else 0), s16(-1),
                         s16(max(dc, 0)), 0, 0, s16(4200 + random.randint(-50, 50)), 0, 0, s16(-2),
                         status, 0])
        b = 0xE100 + 108
        st = 3 if batt > 10 else (4 if batt < -10 else 7)
        self.set(b, f32le(24.5) + f32le(26.0) + f32le(400.0) + f32le(batt / 400) + f32le(batt)
                 + u64le(self.dis_wh) + u64le(self.chg_wh) + f32le(9300) + f32le(9300 * self.soe / 100)
                 + f32le(97.0) + f32le(self.soe) + [st, 0, 0, 0])
        with LOCK:
            has713 = self.b[41438] == 713
        if has713:
            self.set(41442, int(self.soe * 100))
        self.prod_wh += max(ac, 0) * dt / 3600
        self.meter(40121, ac, v, self.prod_wh, 1200)
        self.meter(40295, grid, v, self.exp_wh, self.imp_wh)

    def meter(self, m, grid, v, exp_wh, imp_wh):
        gp = [grid / 3] * 3
        regs = [s16(abs(grid) / 230 * 100)] + [s16(abs(p) / 230 * 100) for p in gp] + [s16(-2)]
        regs += [s16(sum(v) / 3 * 10)] + [s16(x * 10) for x in v] + [s16(x * 17.32) for x in [sum(v) / 3] + v] + [s16(-1)]
        regs += [s16(5000), s16(-2)]
        regs += [s16(grid)] + [s16(p) for p in gp] + [0]
        regs += [s16(abs(grid))] + [s16(abs(p)) for p in gp] + [0]
        regs += [s16(-80)] * 4 + [0]
        regs += [s16(98)] * 4 + [s16(-2)]

        def acc(x):
            x = int(x)
            return [x >> 16, x & 0xFFFF]
        regs += acc(exp_wh) + sum((acc(exp_wh / 3) for _ in range(3)), [])
        regs += acc(imp_wh) + sum((acc(imp_wh / 3) for _ in range(3)), [])
        regs += [0]
        self.set(m + 69, regs)


LOCK = threading.Lock()
SILENT = False
FIXED_SUN = None
REGS = [0] * 65536


class Handler(socketserver.BaseRequestHandler):
    """Minimal Modbus TCP: FC3 read holding, FC16 write multiple, unit 1 only."""

    def handle(self):
        sock = self.request
        while True:
            hdr = sock.recv(7)
            if len(hdr) < 7:
                return
            tid, pid, length, unit = struct.unpack(">HHHB", hdr)
            pdu = b""
            while len(pdu) < length - 1:
                chunk = sock.recv(length - 1 - len(pdu))
                if not chunk:
                    return
                pdu += chunk
            fc = pdu[0]

            def exc(code):
                return bytes([fc | 0x80, code])
            if SILENT and fc == 3 and struct.unpack(">H", pdu[1:3])[0] >= 0xE000:
                continue  # like the real SE7600H: no reply at all for SolarEdge-proprietary registers
            if unit != 1:
                resp = exc(0x0B)
            elif fc == 3:
                addr, cnt = struct.unpack(">HH", pdu[1:5])
                if cnt < 1 or cnt > 125 or addr + cnt > 65536:
                    resp = exc(2)
                else:
                    with LOCK:
                        vals = REGS[addr:addr + cnt]
                    resp = bytes([3, cnt * 2]) + struct.pack(f">{cnt}H", *vals)
            elif fc == 16:
                addr, cnt, nb = struct.unpack(">HHB", pdu[1:6])
                vals = struct.unpack(f">{cnt}H", pdu[6:6 + nb])
                with LOCK:
                    REGS[addr:addr + cnt] = vals
                print(f"WRITE {addr:#06x} <- {list(vals)}", flush=True)
                resp = struct.pack(">BHH", 16, addr, cnt)
            else:
                resp = exc(1)
            sock.sendall(struct.pack(">HHHB", tid, 0, len(resp) + 1, unit) + resp)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=15020)
    ap.add_argument("--sunspec-dump", help="JSON {start, regs} of SunSpec 701-713 registers to serve after the meters")
    ap.add_argument("--silent-proprietary", action="store_true",
                    help="never answer 0xE000+ reads (battery SoC then only via SunSpec 713, like the real unit)")
    ap.add_argument("--sun", type=float, help="fixed sun level 0..1 instead of the 10-minute day cycle (0 = night)")
    a = ap.parse_args()
    global SILENT, FIXED_SUN
    SILENT = a.silent_proprietary
    FIXED_SUN = a.sun
    sim = Sim(REGS)
    sim.tick(0)
    if a.sunspec_dump:
        import json
        d = json.load(open(a.sunspec_dump))
        REGS[d["start"]:d["start"] + len(d["regs"])] = d["regs"]
        print(f"loaded {len(d['regs'])} SunSpec registers at {d['start']}", flush=True)

    def loop():
        last = time.time()
        while True:
            time.sleep(1)
            now = time.time()
            sim.tick(now - last)
            last = now
    threading.Thread(target=loop, daemon=True).start()
    socketserver.ThreadingTCPServer.allow_reuse_address = True
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", a.port), Handler)
    srv.daemon_threads = True
    print(f"fake SolarEdge on 127.0.0.1:{a.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
