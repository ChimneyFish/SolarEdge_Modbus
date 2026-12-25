"""Command line entry point: python3 app.py [options]."""
from __future__ import annotations

import argparse
import atexit
import logging
import os
import signal
import sys
from pathlib import Path

from .analytics import Analytics
from .config import Config
from .cycles import BillCycles
from .energy import BatteryEstimator, FlowConfig
from .modbus import SolarEdge
from .poller import Poller
from .store import Store
from .tariff import Tariff
from .web import create_app

HERE = Path(__file__).resolve().parent.parent
log = logging.getLogger("se-gui")

USAGE = """SolarEdge Modbus dashboard - live telemetry, history, costs and inverter settings.

    python3 app.py                                    # set the inverter IP in Settings -> Connection
    python3 app.py --inverter 192.168.1.50            # or give it on the command line
    python3 app.py --listen 0.0.0.0 --write-token s3cret

Dashboard: http://127.0.0.1:8050.  Settings saved from the GUI go to config.json;
--inverter/--port/--unit on the command line override that file.
"""


def _env_int(*names, default):
    for n in names:
        if os.environ.get(n):
            return int(os.environ[n])
    return default


def parse_args(argv=None):
    ap = argparse.ArgumentParser(description=USAGE, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--inverter", help="inverter IP/hostname (overrides config.json; env SE_HOST)")
    ap.add_argument("--port", type=int, help="Modbus TCP port (default 1502)")
    ap.add_argument("--unit", type=int, help="Modbus unit/device id (default 1)")
    ap.add_argument("--config", default=str(HERE / "config.json"), help="settings file (written by the GUI)")
    ap.add_argument("--interval", type=float, default=3.0, help="poll interval seconds (default 3)")
    ap.add_argument("--listen", default="127.0.0.1", help="web bind address (0.0.0.0 for LAN access)")
    ap.add_argument("--web-port", type=int, default=8050)
    ap.add_argument("--read-only", action="store_true", help="disable all settings writes")
    ap.add_argument("--write-token", default=os.environ.get("SE_WRITE_TOKEN"),
                    help="require this token for settings writes (recommended with --listen 0.0.0.0)")
    ap.add_argument("--meter-invert", action="store_true", help="flip grid meter sign if import/export show reversed")
    ap.add_argument("--data-dir", default=str(HERE / "data"), help="where history.db is stored")
    ap.add_argument("--raw-days", "--retention-days", dest="raw_days", type=int,
                    default=_env_int("SE_RAW_DAYS", "SE_RETENTION_DAYS", default=14),
                    help="keep the raw 3-second samples this many days (default 14; env SE_RAW_DAYS). "
                         "5-minute history and all energy totals are kept forever.")
    g = ap.add_argument_group("garage inverter (Sumry/PowMr via its Siseli RWB1 Wi-Fi dongle, no cloud)")
    g.add_argument("--garage-host", default=os.environ.get("SE_GARAGE_HOST"),
                   help="address the dongle can reach this machine on; turns the garage receiver on (env SE_GARAGE_HOST)")
    g.add_argument("--garage-http-port", type=int, default=_env_int("SE_GARAGE_HTTP_PORT", default=8081),
                   help="port for the dongle's check-in requests (it calls port 80: forward 80 here; default 8081)")
    g.add_argument("--garage-mqtt-port", type=int, default=_env_int("SE_GARAGE_MQTT_PORT", default=1883),
                   help="MQTT port the dongle is told to use (default 1883)")
    g.add_argument("--garage-bind", default=os.environ.get("SE_GARAGE_BIND", "0.0.0.0"),
                   help="address the garage receiver listens on (default all)")
    g.add_argument("--garage-period", type=float, default=float(os.environ.get("SE_GARAGE_PERIOD", 10)),
                   help="seconds between garage readings (default 10)")
    return ap.parse_args(argv)


def main(argv=None):
    a = parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    logging.getLogger("werkzeug").setLevel(logging.WARNING)
    logging.getLogger("pymodbus").setLevel(logging.CRITICAL)
    if a.listen not in ("127.0.0.1", "localhost") and not (a.read_only or a.write_token):
        log.warning("Listening on %s with writes enabled and NO token - anyone on the network can change "
                    "inverter settings. Consider --write-token or --read-only.", a.listen)

    config = Config(Path(a.config))
    host = a.inverter or config.get("host") or os.environ.get("SE_HOST")
    port = a.port or config.get("port") or int(os.environ.get("SE_PORT", 1502))
    unit = a.unit or config.get("unit") or int(os.environ.get("SE_UNIT", 1))

    data_dir = Path(a.data_dir)
    store = Store(data_dir / "history.db", raw_days=a.raw_days)
    store.import_csv_dir(data_dir)  # one-time migration of the CSV logs older versions wrote
    atexit.register(store.close)
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # systemd/docker stop: run atexit, flush history

    try:
        tariff = Tariff(config.get("tariff"))
    except ValueError as e:
        log.warning("tariff in %s ignored: %s", config.path, e)
        tariff = Tariff()
    try:
        cycles = BillCycles(config.get("billing"))
    except ValueError as e:
        log.warning("bill dates in %s ignored: %s", config.path, e)
        cycles = BillCycles()
    analytics = Analytics(store, tariff, config.get("system_kwp"), cycles)

    def save_capacity(wh):
        try:
            config.update(battery_capacity_wh=wh, battery_capacity_learned=True)
        except OSError as e:
            log.warning("could not save learned capacity: %s", e)

    estimator = BatteryEstimator(float(config.get("battery_capacity_wh", 9700)),
                                 bool(config.get("battery_capacity_learned", False)), on_learned=save_capacity)
    flow = FlowConfig(dict(config.get("meter_roles") or {}), bool(config.get("production_separate", False)),
                      -1 if a.meter_invert else 1)
    se = SolarEdge(host, port, unit) if host else None
    poller = Poller(se, a.interval, store, flow, estimator)
    poller.start()

    garage = None
    if a.garage_host:
        from .garage import Garage
        garage = Garage(store, a.garage_host, a.garage_http_port, a.garage_mqtt_port, a.garage_bind, a.garage_period)
        garage.start_when_ready()
        atexit.register(garage.flush)

    app = create_app(poller, analytics, config, a.read_only, a.write_token, garage=garage)
    log.info("Dashboard: http://%s:%d  (inverter %s)", a.listen, a.web_port,
             f"{host}:{port} unit {unit}" if host else "not configured - set it in Settings")
    app.run(host=a.listen, port=a.web_port, threaded=True)
