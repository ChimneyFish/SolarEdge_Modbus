"""Garage inverter receiver, checked against what a real Siseli RWB1 dongle sent (recorded 2026-12-14)."""
import base64
import http.client
import json
import socket
import struct
import time

import pytest

from sedash.garage import Garage, _enc_len, parse_reply, read_cmd, values_from
from sedash.store import Store

# a real dev_prop_post from the garage inverter at dusk
PS4Z = "BQMqAwCyBFcCbghoAAABZAAAABMAswRXAkECDwIQABAAAADcAKofAAABABAOZnA="  # 4501 x21
SGX0 = "BQM6AAACAAAAAwABAGQAeAAeAOEAHQEkAR4ByAAkATwAeAAeAHUUBwALAAsAJAAAAAAABQABAAAAAAAAAGbs"  # 4536 x29


def test_commands_match_the_clouds():
    # the cloud sent exactly these bytes for the same reads
    assert read_cmd(4501, 21).hex() == "0503119500159091"
    assert read_cmd(4521, 8).hex() == "050311a900089094"
    assert read_cmd(4536, 29).hex() == "050311b8001d015e"
    assert read_cmd(5001, 1).hex() == "05031389000150e0"


def test_parse_reply_little_endian_words():
    regs = parse_reply(base64.b64decode(PS4Z), 4501)
    assert regs[4502] == 1202 and regs[4503] == 599 and regs[4506] == 256 and regs[4512] == 577
    regs.update(parse_reply(base64.b64decode(SGX0), 4536))
    v = values_from(regs)
    assert v["grid_v"] == pytest.approx(120.2) and v["batt_v"] == pytest.approx(25.6) and v["batt_soc"] == 100
    assert v["bulk_v"] == pytest.approx(29.2) and v["float_v"] == pytest.approx(28.6) and v["temp_c"] == 36
    assert v["batt_w"] == pytest.approx(25.6 * -19)
    bad = bytearray(base64.b64decode(PS4Z))
    bad[5] ^= 1
    assert parse_reply(bytes(bad), 4501) == {}  # CRC mismatch


@pytest.mark.parametrize("pv, load, chg, dis, grid_v, expect", [
    (0, 621, 0, 28, 120.9, 0.0),       # night: battery covers the garage
    (0, 600, 0, 0, 120.0, 600.0),      # battery idle: grid passes through
    (300, 800, 10, 0, 120.0, 750.0),   # solar short, grid tops up load and charging (25 V x 10 A)
    (1500, 400, 40, 0, 120.0, 0.0),    # solar covers everything
    (0, 600, 0, 0, 0, 0.0),            # no AC input voltage: no grid
    (0, 640, 0, 25, 120.0, 0.0),       # 15 W remainder is losses, not grid
])
def test_grid_estimate(pv, load, chg, dis, grid_v, expect):
    regs = {4505: pv, 4512: load, 4506: 250, 4508: chg, 4509: dis, 4502: grid_v * 10}
    assert values_from(regs)["grid_w_est"] == pytest.approx(expect)


def _frame(start, words):
    body = struct.pack(">BBB", 5, 3, 2 * len(words)) + b"".join(struct.pack("<H", w) for w in words)
    from sedash.garage import crc16
    return base64.b64encode(body + struct.pack("<H", crc16(body))).decode()


def test_energy_and_history(tmp_path):
    store = Store(tmp_path / "h.db")
    g = Garage(store, "127.0.0.1")
    t0 = 1_800_000_000 - 1_800_000_000 % 300
    regs = [0] * 25
    for i in range(30):  # 10 s reports for 5 minutes: PV 1000 W, load 400 W, battery charging 20 A at 25 V
        regs[4505 - 4501], regs[4512 - 4501] = 1000, 400
        regs[4506 - 4501], regs[4508 - 4501], regs[4509 - 4501] = 250, 20, 0
        g.add_frames([("g000", _frame(4501, regs))], now=t0 + i * 10)
    g.add_frames([("g000", _frame(4501, regs))], now=t0 + 300)  # next bucket: the first is written
    # 29 intervals of 10 s land in the first bucket; the one crossing into the next is counted there
    day = time.strftime("%Y-%m-%d", time.localtime(t0))
    tot = store.garage_totals(day, day)
    assert tot["pv_wh"] == pytest.approx(1000 * 290 / 3600, rel=0.01)
    assert tot["load_wh"] == pytest.approx(400 * 290 / 3600, rel=0.01)
    assert tot["batt_chg_wh"] == pytest.approx(500 * 290 / 3600, rel=0.01) and tot["batt_dis_wh"] == 0
    rows = store.garage_series(t0, t0 + 600)
    assert rows[0]["regs"]["4505"] == 1000
    store.close()


def _free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    p = s.getsockname()[1]
    s.close()
    return p


def _mqtt_packet(typ_flags, body):
    return bytes([typ_flags]) + _enc_len(len(body)) + body


def _mqtt_read(sock):
    h = sock.recv(1)[0]
    mult, ln = 1, 0
    while True:
        b = sock.recv(1)[0]
        ln += (b & 127) * mult
        mult *= 128
        if not b & 128:
            break
    body = b""
    while len(body) < ln:
        body += sock.recv(ln - len(body))
    return h, body


def test_dongle_session_end_to_end(tmp_path):
    """Replay the dongle's side of a session: HTTP check-in, then MQTT with acknowledgements."""
    store = Store(tmp_path / "h.db")
    hp, mp = _free_port(), _free_port()
    g = Garage(store, "127.0.0.1", hp, mp, bind="127.0.0.1", period_s=10)
    g.start()
    try:
        c = http.client.HTTPConnection("127.0.0.1", hp, timeout=5)

        def call(method, path, body=None):
            c.request(method, path, body=json.dumps(body) if body is not None else None,
                      headers={"Content-type": "application/json", "Authorization": "Basic eDp5"})
            r = c.getresponse()
            j = json.loads(r.read())
            assert r.status == 200 and j["code"] == 0
            return j["data"]

        assert call("POST", "/dtu/checkin", {"model": "RWB1", "firmwareVerText": "v1.44.5_SolarV72"})["gatherProtocol"]["autoAdaptive"] == 1
        det = call("POST", "/dtu/detectGatherProtocol", {"cmdPath": "", "cmdOut": ""})
        assert det["uart"]["baudRate"] == 2400 and det["detectCmd"]["cmdPath"] == "$/05031389000150E0"
        ref = call("POST", "/dtu/detectGatherProtocol", {"cmdPath": det["detectCmd"]["cmdPath"], "cmdOut": "BQMCAABJhA=="})
        proto = call("GET", f"/dtu/gatherProtocol?protocolNo={ref['gatherProtocol']['protocolNo']}&verCode={ref['gatherProtocol']['verCode']}")
        assert proto["gatherPeriod"] == 10000 and len(proto["gatherSingleDevProps"]) == 3
        assert call("POST", "/dtu/devices/findSingle", {"cmdNo": "scan", "cmdOut": PS4Z})["devSN"]
        mq = call("GET", "/dtu/servers/mqtt")
        assert mq["main"] == {"host": "127.0.0.1", "port": mp, "ssl": 0, "sslCertificate": None}
        assert g.snapshot()["values"]["load_w"] == 577  # the scan reply already counts

        s = socket.create_connection(("127.0.0.1", mp), timeout=5)
        cid = b"dtu_123"
        s.sendall(_mqtt_packet(0x10, b"\x00\x04MQTT\x04\x02\x00\x3c" + struct.pack(">H", len(cid)) + cid))
        assert _mqtt_read(s) == (0x20, b"\x00\x00")
        topic = b"dtu/123/sub/#"
        s.sendall(_mqtt_packet(0x82, b"\x00\x01" + struct.pack(">H", len(topic)) + topic + b"\x00"))
        assert _mqtt_read(s) == (0x90, b"\x00\x01\x00")
        regs = parse_reply(base64.b64decode(PS4Z), 4501)
        regs[4512] = 900
        words = [regs[4501 + i] for i in range(21)] + [0] * 4
        msg = {"c": 1, "t": "EvIeouZQ", "s": "x", "i": 101, "e": 0,
               "b": {"sa": "", "ts": "2026-12-15T00:15:08.000+08:00", "ct": [{"cn": "g000", "co": _frame(4501, words)},
                                                                          {"cn": "zzzz", "co": "junk"}]}}
        pt = b"dtu/123/pub/event/dev_prop_post"
        s.sendall(_mqtt_packet(0x30, struct.pack(">H", len(pt)) + pt + b"\x00" + json.dumps(msg).encode()))
        h, body = _mqtt_read(s)
        tl = struct.unpack(">H", body[:2])[0]
        assert h == 0x30 and body[2:2 + tl] == b"dtu/123/sub/event/dev_prop_post_reply"
        ack = json.loads(body[2 + tl:].lstrip(b"\x00"))
        assert ack["c"] == 1 and ack["t"] == "EvIeouZQ" and ack["i"] == 102 and ack["e"] == 0
        s.sendall(b"\xc0\x00")
        assert _mqtt_read(s) == (0xD0, b"")
        snap = g.snapshot()
        assert snap["connected"] and snap["values"]["load_w"] == 900 and snap["dongle"]["client_id"] == "dtu_123"
        s.close()
    finally:
        g.stop()
        store.close()


def test_api_without_garage(tmp_path):
    from sedash.analytics import Analytics
    from sedash.config import Config
    from sedash.energy import BatteryEstimator, FlowConfig
    from sedash.poller import Poller
    from sedash.tariff import Tariff
    from sedash.web import create_app
    store = Store(tmp_path / "h.db")
    poller = Poller(None, 3.0, store, FlowConfig(), BatteryEstimator())
    c = create_app(poller, Analytics(store, Tariff()), Config(tmp_path / "c.json"), False, None).test_client()
    assert c.get("/api/garage").get_json() == {"enabled": False}
    assert c.get("/api/garage/days").get_json()["days"] == []
    store.close()


def test_start_retries_until_the_address_is_available(tmp_path):
    store = Store(tmp_path / "h.db")
    blocker = socket.socket()
    blocker.bind(("127.0.0.1", 0))
    blocker.listen(1)
    hp = blocker.getsockname()[1]
    g = Garage(store, "127.0.0.1", hp, _free_port(), bind="127.0.0.1")
    g.start_when_ready(retry_s=0.2)  # port busy: must not raise
    assert not hasattr(g, "_servers")
    blocker.close()
    for _ in range(50):
        if hasattr(g, "_servers"):
            break
        time.sleep(0.1)
    assert hasattr(g, "_servers")
    g.stop()
    store.close()
