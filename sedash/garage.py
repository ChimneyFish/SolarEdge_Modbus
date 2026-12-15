"""Garage inverter: a Sumry / PowMr-family inverter read through its Siseli "Plug-RWB1" Wi-Fi dongle,
without the vendor cloud.

The dongle normally checks in over HTTP with ``dtu.access.solar.siseli.com`` (port 80). The cloud tells
it which Modbus RTU commands to send to the inverter, then where to publish the answers over MQTT
(plain text, port 1883). This module plays both parts locally:

* a small HTTP server answering the check-in, protocol and MQTT-server requests (the router points
  the dongle's DNS name, or its port-80 traffic, at this machine);
* a minimal MQTT 3.1.1 server for that one dongle: it acknowledges every message the way the cloud
  does (so the dongle keeps reporting) and decodes the Modbus answers it carries.

Register words arrive little-endian. Labels follow the PowMr register map; the live ones are marked
unconfirmed until checked against the inverter's display. Every 5 minutes the averages of all
registers are stored, so a label fixed later also applies to the history.

This is display-only: nothing here feeds the import/export, tariff or bill calculations.
"""
from __future__ import annotations

import base64
import datetime as dt
import json
import logging
import random
import socket
import socketserver
import string
import struct
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

log = logging.getLogger("se-gui")

SLAVE = 5
UART = {"baudRate": 2400, "dataBit": 8, "parityBit": "NONE", "stopBit": 1}
PROTOCOL_NO = "AM7859853"  # the number the Siseli cloud uses for this inverter family
PROTOCOL_VER = 1012        # ours: differs from the cloud's (12) so the dongle fetches our command list
DETECT = (5001, 1)         # register the cloud probes before handing out the protocol
GATHER = [(4501, 25), (4526, 20), (4546, 20)]  # 4501-4565, in frames the dongle handles
EVENTS = [(4529, 2)]       # fault/warning registers, read as events
BUCKET = 300
MAX_GAP = 120.0            # s: longer gaps between reports are not integrated

# (register, key, label, scale, unit, confirmed)
REGISTERS = [
    (4504, "pv_v", "PV voltage", 0.1, "V", False),
    (4505, "pv_w", "PV power", 1, "W", False),
    (4506, "batt_v", "Battery voltage", 0.1, "V", False),
    (4507, "batt_soc", "Battery charge", 1, "%", False),
    (4508, "batt_chg_a", "Battery charge current", 1, "A", False),
    (4509, "batt_dis_a", "Battery discharge current", 1, "A", False),
    (4512, "load_w", "Load power", 1, "W", False),
    (4513, "load_va", "Load apparent power", 1, "VA", False),
    (4514, "load_pct", "Load", 1, "%", False),
    (4510, "out_v", "Output voltage", 0.1, "V", False),
    (4511, "out_hz", "Output frequency", 0.1, "Hz", False),
    (4502, "grid_v", "Grid (AC input) voltage", 0.1, "V", False),
    (4503, "grid_hz", "Grid frequency", 0.1, "Hz", False),
    (4557, "temp_c", "Inverter temperature", 1, "°C", False),
    (4530, "error", "Error code", 1, "", False),
    (4536, "charger_prio", "Charger source priority", 1, "", True),
    (4537, "output_prio", "Output source priority", 1, "", True),
    (4541, "max_chg_a", "Max charging current", 1, "A", True),
    (4543, "max_util_chg_a", "Max utility charging current", 1, "A", True),
    (4542, "out_v_set", "Output voltage setting", 1, "V", True),
    (4544, "back_to_grid_v", "Back to grid voltage", 0.1, "V", True),
    (4545, "back_to_batt_v", "Back to battery voltage", 0.1, "V", True),
    (4546, "bulk_v", "Bulk charging voltage", 0.1, "V", True),
    (4547, "float_v", "Float charging voltage", 0.1, "V", True),
    (4548, "cutoff_v", "Low battery cut-off", 0.1, "V", True),
]
REG_BY_KEY = {r[1]: r for r in REGISTERS}
ENERGY = ("pv_wh", "load_wh", "batt_chg_wh", "batt_dis_wh")
GRID_PRESENT_V = 90.0  # AC input above this: the grid is connected
GRID_MIN_W = 60.0      # balance below this is inverter losses, not grid draw


# ------------------------------------------------------------------ Modbus RTU framing
def crc16(data: bytes) -> int:
    crc = 0xFFFF
    for b in data:
        crc ^= b
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return crc


def read_cmd(start: int, count: int, slave: int = SLAVE) -> bytes:
    body = struct.pack(">BBHH", slave, 3, start, count)
    return body + struct.pack("<H", crc16(body))


def parse_reply(frame: bytes, start: int) -> dict[int, int]:
    """Registers from a function-3 reply (little-endian words, as this inverter sends them); {} if invalid."""
    if len(frame) < 5 or frame[1] != 3 or crc16(frame[:-2]) != struct.unpack("<H", frame[-2:])[0]:
        return {}
    n = frame[2]
    if len(frame) != n + 5:
        return {}
    return {start + i: frame[3 + 2 * i] | frame[4 + 2 * i] << 8 for i in range(n // 2)}


def _cmd_json(cmd_no: str, frame: bytes) -> dict:
    b64 = base64.b64encode(frame).decode()
    return {"cmdNo": cmd_no, "cmdIn": b64, "cmdInType": 1, "cmdInPayload": {"cmdBase64": b64, "hex": frame.hex().upper()}}


def values_from(regs: dict[int, float]) -> dict[str, float]:
    v = {}
    for reg, key, _label, scale, _unit, _ok in REGISTERS:
        if reg in regs:
            v[key] = round(regs[reg] * scale, 3)
    if "batt_v" in v and "batt_chg_a" in v and "batt_dis_a" in v:
        v["batt_w"] = round(v["batt_v"] * (v["batt_chg_a"] - v["batt_dis_a"]), 1)  # + charging
    # The inverter doesn't report grid power. Estimate it from the balance: whatever the garage and
    # the battery take that solar doesn't cover came from the grid. Small remainders are the
    # inverter's own losses, not grid draw, and with no grid voltage there is no grid at all.
    if all(k in v for k in ("load_w", "batt_w", "pv_w")):
        need = v["load_w"] + v["batt_w"] - v["pv_w"]
        grid_up = v.get("grid_v", 0) >= GRID_PRESENT_V
        v["grid_w_est"] = round(need, 1) if grid_up and need > GRID_MIN_W else 0.0
    return v


# ------------------------------------------------------------------ state
class Garage:
    """Everything the dongle reported, plus the HTTP and MQTT servers it talks to."""

    def __init__(self, store, advertise_host: str, http_port: int = 8081, mqtt_port: int = 1883,
                 bind: str = "0.0.0.0", period_s: float = 10.0):
        self.store, self.advertise_host = store, advertise_host
        self.http_port, self.mqtt_port, self.bind = http_port, mqtt_port, bind
        self.period_ms = int(max(5.0, period_s) * 1000)
        self.lock = threading.Lock()
        self.cmds: dict[str, tuple[int, int]] = {"scan": (4501, 20)}
        for i, (s, c) in enumerate(GATHER):
            self.cmds[f"g{i:03d}"] = (s, c)
        for i, (s, c) in enumerate(EVENTS):
            self.cmds[f"e{i:03d}"] = (s, c)
        self.regs: dict[int, int] = {}
        self.dongle: dict = {}
        self.last_report = None
        self.last_http = None
        self.mqtt_clients = 0
        self.events: list = []
        self._bucket = None
        self._prev = None  # (t, values) of the previous report, for integration

    # ---- what the dongle is told
    def gather_protocol(self) -> dict:
        props = [_cmd_json(no, read_cmd(*self.cmds[no])) for no in self.cmds if no.startswith("g")]
        events = [{**_cmd_json(no, read_cmd(*self.cmds[no])), "fireBytes": []} for no in self.cmds if no.startswith("e")]
        return {"verCode": PROTOCOL_VER, "verText": "local", "gatherPeriod": self.period_ms,
                "reportPeriod": self.period_ms, "encryption": 0, "syncTime": 0, "peakValley": 0, "uart": UART,
                "scanSingleDev": {"slaveAddr": "", **_cmd_json("scan", read_cmd(*self.cmds["scan"]))},
                "gatherSingleDevProps": props, "gatherSingleDevEvents": events, "extendedDeviceCounts": []}

    def protocol_ref(self) -> dict:
        return {"verCode": PROTOCOL_VER, "verText": "local", "verState": 10, "protocolNo": PROTOCOL_NO, "forceUpdate": 0}

    # ---- what the dongle reports
    def add_frames(self, frames: list[tuple[str, str]], now: float | None = None):
        """[(cmdNo, base64 Modbus reply)] from one report."""
        now = now or time.time()
        got = {}
        for no, b64 in frames:
            if no not in self.cmds:
                continue
            try:
                got.update(parse_reply(base64.b64decode(b64), self.cmds[no][0]))
            except (ValueError, TypeError):
                continue
        if not got:
            return
        with self.lock:
            self.regs.update(got)
            self.last_report = now
            vals = values_from(self.regs)
            self._accumulate(now, vals)

    def _accumulate(self, now: float, vals: dict):
        """5-minute averages of every register, and energy integrated between reports."""
        t = int(now // BUCKET) * BUCKET
        if self._bucket and self._bucket["t"] != t:
            self._flush()
        if self._bucket is None:
            self._bucket = {"t": t, "n": 0, "secs": 0.0, "sums": {}, **{k: 0.0 for k in ENERGY}}
        b = self._bucket
        b["n"] += 1
        for reg, v in self.regs.items():
            b["sums"][reg] = b["sums"].get(reg, 0) + v
        if self._prev:
            dt_s = now - self._prev[0]
            if 0 < dt_s <= MAX_GAP:
                p = self._prev[1]
                h = dt_s / 3600
                b["secs"] += dt_s
                if "pv_w" in vals and "pv_w" in p:
                    b["pv_wh"] += (vals["pv_w"] + p["pv_w"]) / 2 * h
                if "load_w" in vals and "load_w" in p:
                    b["load_wh"] += (vals["load_w"] + p["load_w"]) / 2 * h
                if "batt_w" in vals and "batt_w" in p:
                    bw = (vals["batt_w"] + p["batt_w"]) / 2
                    b["batt_chg_wh" if bw > 0 else "batt_dis_wh"] += abs(bw) * h
        self._prev = (now, vals)

    def _flush(self):
        b, self._bucket = self._bucket, None
        if not b or not b["n"]:
            return
        regs = {str(r): round(s / b["n"], 2) for r, s in b["sums"].items()}
        energy = {k: round(b[k], 3) for k in ENERGY}
        self.store.garage_write(b["t"], b["n"], round(b["secs"], 1), {"regs": regs, **energy})

    def flush(self):
        with self.lock:
            self._flush()

    def add_event(self, name: str, body: dict):
        with self.lock:
            self.events = ([{"t": time.time(), "name": name, "body": body}] + self.events)[:20]

    # ---- API
    def snapshot(self) -> dict:
        with self.lock:
            regs = dict(self.regs)
            vals = values_from(regs)
            live = None
            if self._bucket:
                b = self._bucket
                live = {k: b[k] for k in ENERGY}
        rows = [{"reg": r, "key": k, "label": lbl, "value": vals.get(k), "unit": u, "confirmed": ok}
                for r, k, lbl, _s, u, ok in REGISTERS]
        today = self.store.garage_totals(dt.date.today().isoformat(), dt.date.today().isoformat())
        if live:
            for k in ENERGY:
                today[k] = round(today.get(k, 0) + live[k], 3)
        age = time.time() - self.last_report if self.last_report else None
        return {"enabled": True, "connected": age is not None and age < max(60, 3 * self.period_ms / 1000),
                "last_report": self.last_report, "age_s": round(age, 1) if age is not None else None,
                "last_http": self.last_http, "mqtt_clients": self.mqtt_clients,
                "dongle": self.dongle, "values": vals, "rows": rows, "today": today,
                "registers": {str(k): regs[k] for k in sorted(regs)}, "events": self.events[:5],
                "advertise": f"{self.advertise_host}:{self.mqtt_port}", "http_port": self.http_port,
                "period_s": self.period_ms / 1000}

    # ---- servers
    def start(self):
        """Bind both servers and serve in background threads. Raises OSError if a port can't be bound."""
        http = ThreadingHTTPServer((self.bind, self.http_port), _http_handler(self))
        http.daemon_threads = True
        try:
            mqtt = _MQTTServer((self.bind, self.mqtt_port), _mqtt_handler(self))
        except OSError:
            http.server_close()
            raise
        for srv, name in ((http, "garage-http"), (mqtt, "garage-mqtt")):
            threading.Thread(target=srv.serve_forever, name=name, daemon=True).start()
        threading.Thread(target=self._ticker, name="garage-flush", daemon=True).start()
        log.info("Garage dongle receiver: HTTP on %s:%d, MQTT on %s:%d (advertised as %s:%d)",
                 self.bind, self.http_port, self.bind, self.mqtt_port, self.advertise_host, self.mqtt_port)
        self._servers = (http, mqtt)

    def start_when_ready(self, retry_s: float = 15.0):
        """Start now, or keep retrying in the background (e.g. the hotspot address isn't up yet at boot)."""
        try:
            self.start()
            return
        except OSError as e:
            log.warning("garage receiver waiting for %s (%s); retrying every %.0f s", self.bind, e, retry_s)

        def retry():
            while True:
                time.sleep(retry_s)
                try:
                    self.start()
                    return
                except OSError:
                    continue
        threading.Thread(target=retry, name="garage-start", daemon=True).start()

    def stop(self):
        for s in getattr(self, "_servers", ()):
            s.shutdown()
            s.server_close()
        self.flush()

    def _ticker(self):
        while True:  # write a finished bucket even if the dongle went quiet
            time.sleep(30)
            with self.lock:
                if self._bucket and time.time() >= self._bucket["t"] + BUCKET + 30:
                    self._flush()


# ------------------------------------------------------------------ HTTP (the cloud's check-in API)
def _ok(data) -> bytes:
    return json.dumps({"code": 0, "msg": "Success", "data": data}, separators=(",", ":")).encode()


def _http_handler(g: Garage):
    class H(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"
        server_version = "nginx"
        sys_version = ""

        def log_message(self, fmt, *args):
            log.debug("garage http: " + fmt, *args)

        def _body(self) -> dict:
            n = int(self.headers.get("Content-Length") or 0)
            raw = self.rfile.read(n) if n else b""
            try:
                return json.loads(raw) if raw else {}
            except ValueError:
                return {}

        def _send(self, payload: bytes):
            self.send_response(200)
            self.send_header("Content-Type", "application/json;charset=UTF-8")
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            self.wfile.write(payload)

        def do_GET(self):
            self._route(self.path.split("?")[0], {})

        def do_POST(self):
            self._route(self.path.split("?")[0], self._body())

        def _route(self, path, body):
            g.last_http = time.time()
            if path == "/dtu/checkin":
                with g.lock:
                    g.dongle.update({k: body.get(k) for k in ("model", "firmwareVerText") if body.get(k)})
                now = dt.datetime.now(dt.timezone.utc)
                data = {"timeInText": now.isoformat(timespec="milliseconds"), "timeInMills": str(int(now.timestamp() * 1000)),
                        "utcOffset": "+00:00", "outbound": 1, "performanceReportPeriod": 180000, "firmware": None,
                        "gatherProtocol": {"autoAdaptive": 1, "verCode": 0, "verText": "", "verState": 0,
                                           "protocolNo": "", "forceUpdate": 0}}
                log.info("garage dongle checked in: %s", body)
            elif path == "/dtu/detectGatherProtocol":
                if not body.get("cmdPath"):
                    frame = read_cmd(*DETECT)
                    data = {"uart": UART, "gatherProtocol": None,
                            "detectCmd": {"cmdPath": "$/" + frame.hex().upper(), "cmdIn": base64.b64encode(frame).decode()}}
                else:
                    data = {"uart": None, "detectCmd": None, "gatherProtocol": g.protocol_ref()}
            elif path == "/dtu/gatherProtocol":
                data = g.gather_protocol()
            elif path == "/dtu/devices/findSingle":
                if body.get("cmdOut"):
                    g.add_frames([(body.get("cmdNo", "scan"), body["cmdOut"])])
                data = {"devSN": "garage-1"}
            elif path == "/dtu/servers/mqtt":
                srv = {"host": g.advertise_host, "port": g.mqtt_port, "ssl": 0, "sslCertificate": None}
                data = {"main": srv, "mains": [srv]}
            else:
                log.info("garage dongle asked for unknown %s %s", path, body)
                data = None
            self._send(_ok(data))

    return H


# ------------------------------------------------------------------ MQTT (one dongle, QoS 0/1)
class _MQTTServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


def _enc_len(n: int) -> bytes:
    out = bytearray()
    while True:
        b, n = n % 128, n // 128
        out.append(b | (128 if n else 0))
        if not n:
            return bytes(out)


def _publish(topic: str, payload: bytes) -> bytes:
    t = topic.encode()
    body = struct.pack(">H", len(t)) + t + payload
    return b"\x30" + _enc_len(len(body)) + body


def _rand(n=9):
    return "".join(random.choices(string.ascii_letters + string.digits, k=n))


def _mqtt_handler(g: Garage):
    class H(socketserver.BaseRequestHandler):
        def _read(self, n):
            buf = b""
            while len(buf) < n:
                d = self.request.recv(n - len(buf))
                if not d:
                    raise ConnectionError("closed")
                buf += d
            return buf

        def _packet(self):
            h = self._read(1)[0]
            mult, ln = 1, 0
            while True:
                b = self._read(1)[0]
                ln += (b & 127) * mult
                mult *= 128
                if not b & 128:
                    break
                if mult > 128 ** 4:
                    raise ConnectionError("bad length")
            return h, self._read(ln) if ln else b""

        def handle(self):
            self.request.settimeout(300)
            peer = self.client_address[0]
            with g.lock:
                g.mqtt_clients += 1
            try:
                while True:
                    h, body = self._packet()
                    typ = h >> 4
                    if typ == 1:  # CONNECT: keepalive, then client id
                        plen = struct.unpack(">H", body[:2])[0]
                        keep = struct.unpack(">H", body[4 + plen:6 + plen])[0]
                        if keep:
                            self.request.settimeout(keep * 1.5 + 5)
                        cid_len = struct.unpack(">H", body[6 + plen:8 + plen])[0]
                        cid = body[8 + plen:8 + plen + cid_len].decode(errors="replace")
                        with g.lock:
                            g.dongle["client_id"], g.dongle["ip"] = cid, peer
                        log.info("garage dongle connected to MQTT from %s as %s", peer, cid)
                        self.request.sendall(b"\x20\x02\x00\x00")
                    elif typ == 8:  # SUBSCRIBE
                        pid, i, n = body[:2], 2, 0
                        while i < len(body):
                            tl = struct.unpack(">H", body[i:i + 2])[0]
                            i += 2 + tl + 1
                            n += 1
                        self.request.sendall(b"\x90" + _enc_len(2 + n) + pid + b"\x00" * n)
                    elif typ == 3:  # PUBLISH
                        qos = (h >> 1) & 3
                        tl = struct.unpack(">H", body[:2])[0]
                        topic = body[2:2 + tl].decode(errors="replace")
                        i = 2 + tl
                        if qos:
                            self.request.sendall(b"\x40\x02" + body[i:i + 2])
                            i += 2
                        self._on_publish(topic, body[i:])
                    elif typ == 12:  # PINGREQ
                        self.request.sendall(b"\xd0\x00")
                    elif typ == 14:  # DISCONNECT
                        break
            except (ConnectionError, OSError, socket.timeout, struct.error):
                pass
            finally:
                with g.lock:
                    g.mqtt_clients -= 1

        def _on_publish(self, topic: str, payload: bytes):
            parts = topic.split("/")
            if len(parts) < 5 or parts[2] != "pub":
                return
            try:
                msg = json.loads(payload.lstrip(b"\x00").decode())
            except ValueError:
                return
            name, body = parts[-1], msg.get("b") or {}
            if name == "dev_prop_post":
                g.add_frames([(c.get("cn"), c.get("co")) for c in body.get("ct", []) if c.get("co")])
            elif name == "dtu_prop_post":
                with g.lock:
                    g.dongle.update({k: body.get(k) for k in ("md", "sv", "mc", "rs", "ip") if k in body})
            elif name == "dev_event_post":
                if body.get("co"):
                    g.add_frames([(body.get("cn"), body["co"])])
                g.add_event(name, body)
            # acknowledge the way the cloud does, or the dongle keeps resending and stops reporting
            reply = {"c": msg.get("c"), "t": msg.get("t"), "s": _rand(), "i": (msg.get("i") or 0) + 1, "e": 0}
            rt = "/".join(parts[:2] + ["sub"] + parts[3:-1] + [name + "_reply"])
            self.request.sendall(_publish(rt, b"\x00" + json.dumps(reply, separators=(",", ":")).encode()))

    return H
