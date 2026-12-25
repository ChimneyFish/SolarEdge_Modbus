"""Flask app: the dashboard page and its JSON API."""
from __future__ import annotations

import csv
import datetime as dt
import io
import logging
import json
import re
import shutil
import tempfile
import time
import zipfile
from pathlib import Path

from flask import Flask, Response, abort, jsonify, request, send_file, send_from_directory

from .analytics import Analytics, downsample
from .config import Config
from .cycles import BillCycles
from .energy import METER_ROLES
from .modbus import ModbusError, SolarEdge
from .poller import LIVE_FIELDS, NO_TARGET, Poller
from .store import BUCKET, ENERGY_FIELDS
from . import portal_import
from .presets import PRESETS
from .tariff import Tariff

log = logging.getLogger("se-gui")
STATIC = Path(__file__).resolve().parent.parent / "static"
HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _json_body():
    return request.get_json(force=True, silent=True) or {}


def _date_arg(name, default=None):
    v = request.args.get(name, default)
    if not v or not DATE_RE.match(v):
        abort(400, f"{name} must be YYYY-MM-DD")
    try:
        dt.date.fromisoformat(v)
    except ValueError:
        abort(400, f"{name} is not a valid date")
    return v


def create_app(poller: Poller, analytics: Analytics, config: Config, read_only: bool, write_token: str | None,
               garage=None):
    app = Flask(__name__, static_folder=None)
    app.config["MAX_CONTENT_LENGTH"] = 64 * 1024 * 1024  # history uploads: a year of 5-minute data is ~6 MB a device
    store = analytics.store

    def require_token():
        if write_token and request.headers.get("X-Write-Token") != write_token:
            abort(401, "bad or missing write token")

    def current_se() -> SolarEdge:
        se = poller.se
        if se is None:
            raise ModbusError(NO_TARGET)
        return se

    def write_error(msg, code=400):
        return jsonify({"ok": False, "error": msg}), code

    # ---- page
    @app.get("/")
    def index():
        return send_from_directory(STATIC, "index.html")

    @app.get("/static/<path:p>")
    def static_files(p):
        resp = send_from_directory(STATIC, p)
        resp.headers["Cache-Control"] = "no-cache"  # ES modules: always revalidate after an update
        return resp

    # ---- live
    @app.get("/api/data")
    def data():
        with poller.lock:
            snap = dict(poller.snapshot)
        try:
            snap["today"] = analytics.today()
        except Exception as e:  # the live view must never fail because of history
            log.warning("today totals failed: %s", e)
            snap["today"] = {}
        snap["tariff"] = analytics.tariff.describe_now() if analytics.tariff.configured else None
        snap["kwp"] = analytics.kwp
        return jsonify(snap)

    @app.get("/api/history")
    def history():
        """Live chart: the last ``minutes`` from memory (<= 24 h) or from the 5-minute rollups."""
        minutes = max(1.0, float(request.args.get("minutes", 60)))
        points = max(10, min(int(request.args.get("points", 600)), 5000))
        cutoff = time.time() - minutes * 60
        if minutes <= 1440:
            with poller.lock:
                rows = [r for r in poller.history if r["t"] >= cutoff]
        else:
            rows = [{k: r.get(k) for k in LIVE_FIELDS} for r in analytics.series(cutoff, time.time() + BUCKET, 100000)]
        return jsonify(downsample(rows, points, cutoff))

    # ---- history
    @app.get("/api/energy")
    def energy():
        """Energy, cost and performance per day/month/year for start..end (inclusive local dates)."""
        start, end = _date_arg("start"), _date_arg("end")
        group = request.args.get("group", "day")
        if group not in ("day", "month", "year"):
            abort(400, "group must be day, month or year")
        if start > end:
            abort(400, "start is after end")
        return jsonify(analytics.energy(start, end, group))

    @app.get("/api/bill")
    def bill():
        """kWh and cost per TOU period for start..end as one bill, to check against the utility's."""
        start, end = _date_arg("start"), _date_arg("end")
        if start > end:
            abort(400, "start is after end")
        if (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days > 400:
            abort(400, "range too long (max 400 days)")
        return jsonify(analytics.bill(start, end))

    @app.get("/api/bills")
    def bills():
        """Every bill with a day in start..end (default: all history), whole, with its TOU rows and bank."""
        today = dt.date.today().isoformat()
        start = _date_arg("start", store.first_day() or today)
        end = _date_arg("end", today)
        if start > end:
            abort(400, "start is after end")
        return jsonify(analytics.bills(start, end))

    @app.get("/api/production")
    def production():
        """Solar per day for the last N days: this system beside the garage. For the graph only, never the bill."""
        try:
            n = max(1, min(int(request.args.get("days", 30)), 366))
        except ValueError:
            abort(400, "days must be a number")
        today = dt.date.today()
        days = [(today - dt.timedelta(days=i)).isoformat() for i in reversed(range(n))]
        garage_days = {d["day"]: d["pv_wh"] for d in store.garage_days(days[0], days[-1])}
        out = []
        for d in days:
            a = analytics.day(d)
            known = a and a["nosolar_secs"] < (a["secs"] + a["fill_secs"]) / 2  # else only the grid side was recorded
            out.append({"day": d, "solaredge_wh": round(a["solar_wh"], 1) if known else None, "garage_wh": garage_days.get(d)})
        return jsonify({"days": out, "garage": bool(garage_days)})

    @app.get("/api/series")
    def series():
        """Time series from the 5-minute rollups: ?day=YYYY-MM-DD, or ?start=&end= (epoch seconds)."""
        points = max(10, min(int(request.args.get("points", 600)), 5000))
        if request.args.get("day"):
            d = dt.date.fromisoformat(_date_arg("day"))
            start = time.mktime(d.timetuple())
            end = time.mktime((d + dt.timedelta(days=1)).timetuple())
        else:
            try:
                start, end = float(request.args["start"]), float(request.args["end"])
            except (KeyError, ValueError):
                abort(400, "give day=YYYY-MM-DD or start/end epoch seconds")
        if end - start > 400 * 86400:
            abort(400, "range too long (max 400 days)")
        return jsonify({"start": start, "end": end, "bucket": BUCKET,
                        "rows": analytics.series(start, end, points)})

    @app.get("/api/export.csv")
    def export_csv():
        start, end = _date_arg("start"), _date_arg("end")
        res = request.args.get("res", "day")
        cur = analytics.tariff.currency
        buf = io.StringIO()
        w = csv.writer(buf)
        kwh = lambda v: "" if v is None else round(v / 1000, 4)  # noqa: E731
        money = lambda v: "" if v is None else round(v, 4)  # noqa: E731
        num = lambda v, n=2: "" if v is None else round(v, n)  # noqa: E731
        if res == "5m":
            if (dt.date.fromisoformat(end) - dt.date.fromisoformat(start)).days > 400:
                abort(400, "5-minute export is limited to 400 days")
            t0 = time.mktime(dt.date.fromisoformat(start).timetuple())
            t1 = time.mktime((dt.date.fromisoformat(end) + dt.timedelta(days=1)).timetuple())
            vals = ["pv", "load", "grid", "battery", "soe", "ac_power", "ac_va", "ac_var", "ac_pf", "ac_freq",
                    "ac_voltage", "dc_voltage", "temp", "grid_voltage", "grid_freq", "grid_pf"]
            w.writerow(["time"] + [k.replace("_wh", "_kwh") for k in ENERGY_FIELDS]
                       + [f"import_cost_{cur}", f"export_credit_{cur}"] + [f"avg_{k}" for k in vals]
                       + ["pv_max_w", "load_max_w", "filled_secs", "total_used_kwh", "produced_kwh", "tou_period"])
            for r in store.rows(t0, t1):
                irate, period, erate, _ = analytics.tariff.at(r["t"] + BUCKET / 2)
                w.writerow([dt.datetime.fromtimestamp(r["t"]).isoformat(timespec="minutes")]
                           + [kwh(r[k]) for k in ENERGY_FIELDS]
                           + [money((r["import_wh"] or 0) / 1000 * irate), money((r["export_wh"] or 0) / 1000 * erate)]
                           + [num(r[k]) for k in vals] + [num(r["pv_max"]), num(r["load_max"]), num(r["fill_secs"], 0),
                              kwh(r["home_wh"]), kwh(r["solar_wh"]), period])
        elif res in ("day", "month", "year", "bill"):
            d = analytics.bills(start, end) if res == "bill" else analytics.energy(start, end, res)
            names = [n for n in analytics.tariff.period_names()
                     if any(p["name"] == n for b in d["buckets"] for p in b.get("tou", []))]
            tou_cols = [f"{k}_{n}_kwh" for n in names for k in ("import", "export")]
            bill_cols = [f"{k}_{n}_kwh" for n in names for k in ("bank_used", "billed", "banked", "bank_after")] \
                if res == "bill" and d["per_period"] else []

            def extra(b):
                tou = {p["name"]: p for p in b.get("tou", [])}
                out = [kwh(b["home_wh"]), kwh(b["solar_wh"])]
                out += [kwh(tou.get(n, {}).get(f"{k}_wh", 0.0)) for n in names for k in ("import", "export")]
                if bill_cols:
                    rows = {r["name"]: r for r in b["rows"]}
                    for n in names:
                        out += [rows.get(n, {}).get(f"{k}_kwh", 0.0) for k in ("bank_used", "billed", "banked")]
                        out.append(b["bank_out_kwh"].get(n, 0.0))
                return out + ([b["closes"], b["end"]] if res == "bill" else [])

            w.writerow([res] + [k.replace("_wh", "_kwh") for k in ENERGY_FIELDS]
                       + [f"import_cost_{cur}", f"export_credit_{cur}", f"bill_{cur}", f"savings_{cur}",
                          "self_sufficiency_pct", "self_consumption_pct", "specific_yield_kwh_per_kwp",
                          "pv_peak_w", "coverage_pct", "filled_pct", "total_used_kwh", "produced_kwh"]
                       + tou_cols + bill_cols + (["bill_end", "data_through"] if res == "bill" else []))
            for b in d["buckets"]:
                w.writerow([b["key"]] + [kwh(b[k]) for k in ENERGY_FIELDS]
                           + [money(b["import_cost"]), money(b["export_credit"] - b["surplus_adjustment"]),
                              money(b["bill"]), money(b["savings"]), b["self_sufficiency_pct"],
                              b["self_consumption_pct"], b["specific_yield"], num(b.get("pv_peak_w"), 0),
                              b["coverage_pct"], b["filled_pct"]] + extra(b))
        else:
            abort(400, "res must be 5m, day, month, year or bill")
        name = f"solar-{res}-{start}_to_{end}.csv"
        return Response(buf.getvalue(), mimetype="text/csv",
                        headers={"Content-Disposition": f'attachment; filename="{name}"'})

    @app.get("/api/daily")
    def daily():
        """Per-day totals for the last N days (kept for scripts; the History tab uses /api/energy)."""
        days = max(1, min(int(request.args.get("days", 30)), 3660))
        today = dt.date.today()
        d = analytics.energy((today - dt.timedelta(days=days - 1)).isoformat(), today.isoformat(), "day")
        keep = ENERGY_FIELDS + ["pv_peak_w", "import_cost", "export_credit", "savings", "bill", "partial"]
        return jsonify({"first_day": d["first_day"],
                        "days": [{"day": b["key"], **{k: b.get(k) for k in keep}} for b in d["buckets"]]})

    @app.get("/api/storage")
    def storage():
        return jsonify(store.stats())

    # ---- site: system size + tariff
    @app.get("/api/site")
    def site_get():
        t = analytics.tariff
        return jsonify({"system_kwp": analytics.kwp, "tariff": t.cfg, "configured": t.configured,
                        "now": t.describe_now(), "token_required": bool(write_token), "presets": PRESETS,
                        "unpriced": t.unpriced()})

    @app.post("/api/site")
    def site_set():
        require_token()
        body = _json_body()
        kwp = body.get("system_kwp")
        if kwp in ("", None):
            kwp = None
        else:
            try:
                kwp = float(kwp)
            except (TypeError, ValueError):
                return write_error("system size must be a number (kWp)")
            if not 0 < kwp <= 10000:
                return write_error("system size must be between 0 and 10000 kWp")
        try:
            tariff = Tariff(body.get("tariff"))
        except ValueError as e:
            return write_error(str(e))
        try:
            config.update(system_kwp=kwp, tariff=tariff.cfg)
        except OSError as e:
            return write_error(f"could not write {config.path}: {e}", 500)
        analytics.kwp, analytics.tariff = kwp, tariff
        log.warning("SITE settings changed: %s kWp, tariff %s (from %s)", kwp, tariff.rev, request.remote_addr)
        return jsonify({"ok": True, "now": tariff.describe_now(), "configured": tariff.configured})

    # ---- bill dates and the kWh bank printed on a bill
    def billing_json(cycles: BillCycles) -> dict:
        today = dt.date.today()
        first = min(dt.date.fromisoformat(store.first_day() or today.isoformat()), today)
        upcoming = cycles.bill_of(today)[1] + dt.timedelta(days=1)
        return {"billing": cycles.cfg, "bills": cycles.describe(first, upcoming) if cycles.configured else [],
                "periods": analytics.tariff.period_names(), "tou_match": analytics.tariff.cfg["export"]["tou_match"],
                "bank": analytics.tariff.cfg["export"]["netting"] == "bank"}

    @app.get("/api/billing")
    def billing_get():
        """Bill dates. With ?start=&months= it previews those instead of the saved ones."""
        cycles = analytics.cycles
        if request.args.get("start"):
            try:
                cycles = BillCycles({"start": _date_arg("start"), "months": int(request.args.get("months", 2))})
            except ValueError as e:
                abort(400, str(e))
        return jsonify(billing_json(cycles))

    @app.post("/api/billing")
    def billing_set():
        require_token()
        try:
            cycles = BillCycles(_json_body())
        except ValueError as e:
            return write_error(str(e))
        try:
            config.update(billing=cycles.cfg)
        except OSError as e:
            return write_error(f"could not write {config.path}: {e}", 500)
        analytics.cycles = cycles
        log.warning("BILL dates changed: %s (from %s)", cycles.cfg, request.remote_addr)
        return jsonify({"ok": True, **billing_json(cycles)})

    # ---- history import from the SolarEdge monitoring portal
    @app.post("/api/import/portal")
    def import_portal():
        """Body: {"files": [{"name", "text"}], "roles": {device: role}, "dry_run": bool}.

        Dry run (or no roles): list the devices found with a guessed role. Otherwise import."""
        require_token()
        if read_only:
            return write_error("dashboard is read-only", 403)
        body = _json_body()
        files = [(str(f.get("name", "file"))[:200], str(f.get("text", ""))) for f in body.get("files") or []
                 if isinstance(f, dict)]
        if not files:
            return write_error("no files uploaded")
        try:
            devices = portal_import.scan(files)
            roles = body.get("roles")
            if body.get("dry_run") or not isinstance(roles, dict):
                return jsonify({"ok": True, "devices": devices, "roles": portal_import.ROLE_LABELS})
            bad = [r for r in roles.values() if r not in portal_import.ROLES]
            if bad:
                return write_error(f"unknown role {bad[0]!r}")
            used = [r for r in roles.values() if r != "ignore"]
            dup = next((r for r in set(used) if used.count(r) > 1), None)
            if dup:
                return write_error(f"two devices are set as {portal_import.ROLE_LABELS[dup]}")
            parts = portal_import.buckets(files, roles, BUCKET)
        except portal_import.ImportError_ as e:
            return write_error(str(e))
        res = store.import_portal(parts)
        return jsonify({"ok": True, **res, "summary": store.portal_summary()})

    @app.get("/api/import/portal")
    def import_portal_summary():
        return jsonify(store.portal_summary())

    # ---- garage inverter (display only)
    @app.get("/api/garage")
    def garage_now():
        if garage is None:
            return jsonify({"enabled": False})
        return jsonify(garage.snapshot())

    @app.get("/api/garage/days")
    def garage_days():
        end = _date_arg("end", dt.date.today().isoformat())
        start = _date_arg("start", (dt.date.fromisoformat(end) - dt.timedelta(days=29)).isoformat())
        if start > end:
            abort(400, "start is after end")
        return jsonify({"days": store.garage_days(start, end), "total": store.garage_totals(start, end)})

    @app.get("/api/garage/series")
    def garage_series():
        day = _date_arg("day", dt.date.today().isoformat())
        t0 = time.mktime(dt.date.fromisoformat(day).timetuple())
        rows = store.garage_series(t0, t0 + 86400 + 3600)
        from .garage import REGISTERS
        keys = {str(r): (k, s) for r, k, _l, s, _u, _ok in REGISTERS}
        out = []
        for r in rows:
            if dt.datetime.fromtimestamp(r["t"]).date().isoformat() != day:
                continue
            v = {"t": r["t"]}
            for reg, val in (r.get("regs") or {}).items():
                if reg in keys:
                    v[keys[reg][0]] = round(val * keys[reg][1], 2)
            out.append(v)
        return jsonify({"day": day, "rows": out})

    # ---- backup / restore: everything needed to rebuild the dashboard on another machine
    @app.get("/api/backup")
    def backup():
        """A .zip with a consistent copy of history.db, config.json and a short manifest."""
        require_token()
        tmp = Path(tempfile.mkdtemp(prefix="sedash-backup-"))
        try:
            db = tmp / "history.db"
            store.backup_to(db)
            stats = store.stats()
            manifest = {"app": "solaredge-dashboard", "format": 1, "created": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
                        "first_day": stats["first_day"], "rollups": stats["rollups"], "raw_samples": stats["raw_samples"]}
            out = tmp / "backup.zip"
            with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as z:
                z.write(db, "history.db")
                z.writestr("config.json", json.dumps(config._load(), indent=2) + "\n")
                z.writestr("manifest.json", json.dumps(manifest, indent=2) + "\n")
            db.unlink()
            name = f"solaredge-backup-{dt.date.today().isoformat()}.zip"
            resp = send_file(out, mimetype="application/zip", as_attachment=True, download_name=name, max_age=0)
            resp.call_on_close(lambda: shutil.rmtree(tmp, ignore_errors=True))
            log.warning("BACKUP downloaded (%d five-minute rows) by %s", stats["rollups"], request.remote_addr)
            return resp
        except Exception:
            shutil.rmtree(tmp, ignore_errors=True)
            raise

    def apply_settings(cfg: dict) -> list[str]:
        """Apply the settings saved in a backup, the same way the Settings tab would. Returns what changed."""
        done, values = [], {}
        cycles = BillCycles(cfg.get("billing"))  # ValueError -> caller, before anything is changed
        if "tariff" in cfg or "system_kwp" in cfg:
            tariff = Tariff(cfg.get("tariff"))  # ValueError -> caller
            kwp = cfg.get("system_kwp")
            kwp = float(kwp) if isinstance(kwp, (int, float)) and 0 < kwp <= 10000 else None
            values.update(system_kwp=kwp, tariff=tariff.cfg)
            analytics.kwp, analytics.tariff = kwp, tariff
            done.append("rates and system size")
        if cycles.configured:
            values.update(billing=cycles.cfg)
            analytics.cycles = cycles
            done.append("bill dates")
        roles = cfg.get("meter_roles")
        if isinstance(roles, dict) and all(r in METER_ROLES for r in roles.values()):
            values.update(meter_roles={str(k): v for k, v in roles.items()},
                          production_separate=bool(cfg.get("production_separate", False)))
            poller.flow.meter_roles = values["meter_roles"]
            poller.flow.production_separate = values["production_separate"]
            poller._full_due = True
            done.append("meter roles")
        cap = cfg.get("battery_capacity_wh")
        if isinstance(cap, (int, float)) and 1000 <= cap <= 100000:
            values.update(battery_capacity_wh=float(cap), battery_capacity_learned=bool(cfg.get("battery_capacity_learned")))
            poller.estimator.capacity_wh, poller.estimator.learned = float(cap), values["battery_capacity_learned"]
            done.append("battery capacity")
        host = str(cfg.get("host") or "").strip()
        port, unit = cfg.get("port", 1502), cfg.get("unit", 1)
        if HOST_RE.match(host) and isinstance(port, int) and 1 <= port <= 65535 and isinstance(unit, int) and 1 <= unit <= 247:
            values.update(host=host, port=port, unit=unit)
            cur = poller.se
            if cur is None or (cur.host, cur.port, cur.unit) != (host, port, unit):
                poller.switch(SolarEdge(host, port, unit))
            done.append(f"inverter {host}:{port}")
        if values:
            config.update(**values)
        poller.wake.set()
        return done

    @app.post("/api/backup/restore")
    def restore():
        """Multipart upload: ``backup`` (.zip from /api/backup, or a bare history.db) and ``settings`` (1 = apply them too)."""
        require_token()
        if read_only:
            return write_error("dashboard is read-only", 403)
        request.max_content_length = 2 * 1024 ** 3  # years of history; streamed to a temp file, not held in memory
        f = request.files.get("backup")
        if f is None or not f.filename:
            return write_error("choose a backup file")
        tmp = Path(tempfile.mkdtemp(prefix="sedash-restore-"))
        try:
            up = tmp / "upload"
            f.save(up)
            cfg = None
            db = tmp / "history.db"
            if zipfile.is_zipfile(up):
                with zipfile.ZipFile(up) as z:
                    names = set(z.namelist())
                    if "history.db" not in names:
                        return write_error("this .zip is not a dashboard backup (no history.db inside)")
                    with z.open("history.db") as src, open(db, "wb") as dst:
                        shutil.copyfileobj(src, dst, 1 << 20)
                    if "config.json" in names:
                        try:
                            cfg = json.loads(z.read("config.json"))
                        except ValueError:
                            cfg = None
            else:
                up.rename(db)
            try:
                result = store.restore_from(db)
            except ValueError as e:
                return write_error(str(e))
            result["settings"] = []
            if request.form.get("settings") in ("1", "true", "on") and isinstance(cfg, dict):
                try:
                    result["settings"] = apply_settings(cfg)
                except (ValueError, OSError) as e:
                    result["settings_error"] = str(e)
            log.warning("RESTORE from %s by %s: %s", f.filename, request.remote_addr, result)
            return jsonify({"ok": True, **result})
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    # ---- inverter controls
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
        body = _json_body()
        if "value" not in body:
            abort(400, "missing value")
        try:
            before = poller.settings.get(key)
            after = current_se().write_setting(key, body["value"])
        except (ValueError, ModbusError) as e:
            return write_error(str(e))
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
            return write_error("addr (dec or 0x hex) and count 1-125 required")
        except ModbusError as e:
            return write_error(str(e))
        return jsonify({"ok": True, "addr": addr, "registers": regs})

    # ---- connection
    @app.get("/api/connection")
    def connection_get():
        se = poller.se
        with poller.lock:
            snap = poller.snapshot
        return jsonify({"host": se.host if se else "", "port": se.port if se else 1502,
                        "unit": se.unit if se else 1, "connected": bool(snap.get("connected")),
                        "error": snap.get("error"), "config_file": str(config.path),
                        "token_required": bool(write_token)})

    @app.post("/api/connection")
    def connection_set():
        require_token()
        body = _json_body()
        host = str(body.get("host", "")).strip()
        try:
            port, unit = int(body.get("port", 1502)), int(body.get("unit", 1))
        except (TypeError, ValueError):
            return write_error("port and unit id must be whole numbers")
        if not HOST_RE.match(host):
            return write_error("enter a valid IP address or hostname")
        if not 1 <= port <= 65535:
            return write_error("port must be 1-65535")
        if not 1 <= unit <= 247:
            return write_error("unit id must be 1-247")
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
            return write_error(f"unknown action {action!r}")
        try:
            config.update(host=host, port=port, unit=unit)
        except OSError as e:
            candidate.close()
            return write_error(f"could not write {config.path}: {e}", 500)
        poller.switch(candidate)
        log.warning("CONNECTION changed to %s:%d unit %d (from %s)", host, port, unit, request.remote_addr)
        return jsonify({"ok": True, "saved": True, "error": err,
                        **({"model": info["model"], "serial": info["serial"], "version": info["version"]} if info else {})})

    # ---- current settings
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

    # ---- meter roles & battery
    @app.get("/api/meter-config")
    def meter_config_get():
        with poller.lock:
            meters = poller.snapshot.get("meters") or []
        est = poller.estimator
        return jsonify({"roles": METER_ROLES, "assigned": poller.flow.meter_roles,
                        "production_separate": poller.flow.production_separate,
                        "battery_capacity_wh": est.capacity_wh, "battery_capacity_learned": est.learned,
                        "meters": [{k: m.get(k) for k in ("index", "serial", "model", "manufacturer", "option",
                                                          "auto_role", "role", "power")} for m in meters]})

    @app.post("/api/meter-config")
    def meter_config_set():
        require_token()
        body = _json_body()
        roles = body.get("assigned", {})
        if not isinstance(roles, dict) or any(r not in METER_ROLES or not str(sn).strip() for sn, r in roles.items()):
            return write_error(f"roles must map serial -> one of {list(METER_ROLES)}")
        picked = [r for r in roles.values() if r != "ignore"]
        dupes = {r for r in picked if picked.count(r) > 1}
        if dupes:
            return write_error("only one meter per role: " + ", ".join(METER_ROLES[d] for d in dupes))
        values = {"meter_roles": {str(k).strip(): v for k, v in roles.items()},
                  "production_separate": bool(body.get("production_separate", False))}
        est = poller.estimator
        cap = None
        if body.get("battery_capacity_wh") not in (None, ""):
            try:
                cap = float(body["battery_capacity_wh"])
            except (TypeError, ValueError):
                return write_error("battery capacity must be a number (Wh)")
            if not 1000 <= cap <= 100000:
                return write_error("battery capacity must be 1–100 kWh")
            if abs(cap - est.capacity_wh) > 1:  # user override: stop treating it as learned
                values.update(battery_capacity_wh=cap, battery_capacity_learned=False)
            else:
                cap = None
        try:
            config.update(**values)
        except OSError as e:
            return write_error(f"could not write {config.path}: {e}", 500)
        if cap is not None:
            est.capacity_wh, est.learned = cap, False
        poller.flow.meter_roles = values["meter_roles"]
        poller.flow.production_separate = values["production_separate"]
        poller._full_due = True
        log.warning("METER ROLES set to %s, production_separate=%s", poller.flow.meter_roles,
                    poller.flow.production_separate)
        poller.wake.set()
        return jsonify({"ok": True})

    @app.post("/api/rediscover")
    def rediscover():
        if poller.se is not None:
            poller.se.rediscover()
        poller.request_refresh()
        return jsonify({"ok": True})

    return app
