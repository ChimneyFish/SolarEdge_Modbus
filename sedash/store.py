"""History storage in SQLite: raw samples for a few weeks, 5-minute rollups forever.

Tables
  samples    one row per poll (~3 s): power flow, electrical detail and the lifetime energy counters.
             Deleted after ``raw_days``.
  rollup_5m  one row per 5 minutes, kept forever (~55 MB per year): energy in Wh for the interval,
             plus average / min / max of every reading. Days, months and years are summed from these.

Energy is *metered*: wherever the inverter, meter or battery reports a lifetime counter, the energy
for an interval is the counter's increase, so totals match the meters and survive gaps in polling.
Power is integrated only when no counter exists (e.g. a battery that reports state of charge only).
A gap between polls longer than ``MAX_GAP`` is filled from the counters: the energy is spread evenly
over the 5-minute buckets the gap spans (and counted as ``fill_secs``) instead of being lost.
"""
from __future__ import annotations

import csv
import gzip
import json
import logging
import re
import sqlite3
import threading
import time
from collections import defaultdict
from pathlib import Path

log = logging.getLogger("se-gui")

BUCKET = 300          # s - rollup resolution
MAX_GAP = 300         # s - polls further apart are a gap: no power integration across it
MAX_FILL = 7 * 86400  # s - counter deltas across longer gaps are discarded (device off / swapped)
MAX_POWER_W = 100_000  # plausibility ceiling for counter deltas (a reset or device swap looks like a huge jump)

POWER_FIELDS = ["pv", "load", "grid", "battery", "ac_power", "dc_power", "ac_va", "ac_var", "grid_var"]
REAL_FIELDS = ["soe", "ac_pf", "ac_freq", "ac_voltage", "dc_voltage", "temp", "grid_voltage", "grid_freq", "grid_pf"]
COUNTER_FIELDS = ["produced_wh", "imported_wh", "exported_wh", "charged_wh", "discharged_wh"]
VALUE_FIELDS = POWER_FIELDS + REAL_FIELDS
SAMPLE_FIELDS = ["t"] + VALUE_FIELDS + COUNTER_FIELDS
MINMAX_FIELDS = ["pv", "load", "grid", "battery", "soe", "ac_voltage", "grid_voltage", "ac_freq", "grid_freq", "temp"]
ENERGY_FIELDS = ["solar_wh", "home_wh", "import_wh", "export_wh", "charge_wh", "discharge_wh", "inverter_wh"]
ROLLUP_COLS = (["t", "day", "n", "secs", "fill_secs", "metered_secs"] + ENERGY_FIELDS + VALUE_FIELDS
               + [f"{f}_min" for f in MINMAX_FIELDS] + [f"{f}_max" for f in MINMAX_FIELDS])
DAY_CSV_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})\.csv(\.gz)?$")


def day_of(t: float) -> str:
    return time.strftime("%Y-%m-%d", time.localtime(t))


# --------------------------------------------------------------------------- energy between two samples
def _delta(prev, cur, k, dt):
    a, b = prev.get(k), cur.get(k)
    if a is None or b is None:
        return None
    d = b - a
    if d < 0 or d > MAX_POWER_W * dt / 3600 + 100:
        return None  # counter reset, device swap or role change - not energy
    return float(d)


def _integrate(prev, cur, k, dt, sign=1):
    if dt > MAX_GAP:
        return None
    vals = [max(sign * v, 0.0) for v in (prev.get(k), cur.get(k)) if v is not None]
    return sum(vals) / len(vals) * dt / 3600 if vals else None


def energy_step(prev: dict, cur: dict):
    """Energy (Wh) between two consecutive samples -> (energies, seconds, metered, counted) or None.
    ``metered``: grid import/export came from counters; ``counted``: at least one counter was usable.

    Counters first, integrated power as the fallback:
      import/export    grid meter counters        | grid power (+ export)
      charge/discharge battery lifetime counters  | battery power (+ charge)
      inverter         inverter (+ separate production meter) lifetime counter | AC power
      solar            no battery: inverter counter; DC battery with counters: inverter + charged - discharged
                       (the inverter's AC output includes what the battery gives back) | PV power
      home             inverter + import - export, when all three are counters | load power
    """
    dt = cur["t"] - prev["t"]
    if dt <= 0 or dt > MAX_FILL:
        return None
    d = {k: _delta(prev, cur, k, dt) for k in COUNTER_FIELDS}

    def pick(counter, power, sign=1):
        v = d[counter]
        return v if v is not None else _integrate(prev, cur, power, dt, sign)

    prod, imp, exp, chg, dis = (d["produced_wh"], d["imported_wh"], d["exported_wh"],
                                d["charged_wh"], d["discharged_wh"])
    has_batt = cur.get("soe") is not None or cur.get("battery") is not None
    if not has_batt and prod is not None:
        solar = prod
    elif has_batt and None not in (prod, chg, dis):
        solar = max(prod + chg - dis, 0.0)
    else:
        solar = _integrate(prev, cur, "pv", dt)
    home = max(prod + imp - exp, 0.0) if None not in (prod, imp, exp) else _integrate(prev, cur, "load", dt)
    e = {
        "solar_wh": solar, "home_wh": home,
        "import_wh": pick("imported_wh", "grid", -1), "export_wh": pick("exported_wh", "grid", 1),
        "charge_wh": pick("charged_wh", "battery", 1), "discharge_wh": pick("discharged_wh", "battery", -1),
        "inverter_wh": pick("produced_wh", "ac_power", 1),
    }
    e = {k: (v or 0.0) for k, v in e.items()}
    return e, dt, imp is not None and exp is not None, any(v is not None for v in d.values())


# --------------------------------------------------------------------------- one 5-minute bucket
class Bucket:
    __slots__ = ("t", "n", "secs", "fill_secs", "metered_secs", "e", "acc", "lo", "hi")

    def __init__(self, t: int):
        self.t = int(t)
        self.n = 0
        self.secs = self.fill_secs = self.metered_secs = 0.0
        self.e = dict.fromkeys(ENERGY_FIELDS, 0.0)
        self.acc: dict = {}  # field -> [sum, count]
        self.lo: dict = {}
        self.hi: dict = {}

    def add_energy(self, e: dict, secs: float, metered: bool, fill=False):
        for k, v in e.items():
            self.e[k] += v
        if fill:
            self.fill_secs += secs
        else:
            self.secs += secs
        if metered:
            self.metered_secs += secs

    def add_values(self, s: dict):
        self.n += 1
        for f in VALUE_FIELDS:
            v = s.get(f)
            if v is None:
                continue
            a = self.acc.setdefault(f, [0.0, 0])
            a[0] += v
            a[1] += 1
        for f in MINMAX_FIELDS:
            v = s.get(f)
            if v is not None:
                self.lo[f] = min(self.lo.get(f, v), v)
                self.hi[f] = max(self.hi.get(f, v), v)

    def merge(self, o: "Bucket"):
        self.n += o.n
        self.secs += o.secs
        self.fill_secs += o.fill_secs
        self.metered_secs += o.metered_secs
        for k in ENERGY_FIELDS:
            self.e[k] += o.e[k]
        for f, (s, c) in o.acc.items():
            a = self.acc.setdefault(f, [0.0, 0])
            a[0] += s
            a[1] += c
        for f, v in o.lo.items():
            self.lo[f] = min(self.lo.get(f, v), v)
        for f, v in o.hi.items():
            self.hi[f] = max(self.hi.get(f, v), v)

    def row(self) -> dict:
        r = {"t": self.t, "day": day_of(self.t), "n": self.n, "secs": round(self.secs, 1),
             "fill_secs": round(self.fill_secs, 1), "metered_secs": round(self.metered_secs, 1)}
        r.update({k: round(v, 3) for k, v in self.e.items()})
        for f in VALUE_FIELDS:
            a = self.acc.get(f)
            r[f] = round(a[0] / a[1], 3) if a and a[1] else None
        for f in MINMAX_FIELDS:
            r[f + "_min"], r[f + "_max"] = self.lo.get(f), self.hi.get(f)
        return r

    @classmethod
    def from_row(cls, r) -> "Bucket":
        b = cls(r["t"])
        b.n, b.secs, b.fill_secs, b.metered_secs = r["n"], r["secs"], r["fill_secs"], r["metered_secs"]
        for k in ENERGY_FIELDS:
            b.e[k] = r[k] or 0.0
        w = max(r["n"], 1)  # averages are re-weighted by sample count when merging
        for f in VALUE_FIELDS:
            if r[f] is not None:
                b.acc[f] = [r[f] * w, w]
        for f in MINMAX_FIELDS:
            if r[f + "_min"] is not None:
                b.lo[f] = r[f + "_min"]
            if r[f + "_max"] is not None:
                b.hi[f] = r[f + "_max"]
        return b


def _portal_bucket(t: int, roles: dict) -> Bucket | None:
    """One rollup bucket from the portal data of each device role (see sedash.portal_import).

    Same definitions as ``energy_step``: the production meter / inverter measures the inverter's AC
    output, which with a DC-coupled battery includes what the battery gives back. So
    home = output + import - export, and solar (from the panels) = output + charged - discharged.
    """
    g, b = roles.get("grid", {}), roles.get("battery", {})
    out = roles.get("production") or roles.get("inverter") or {}
    secs = max((r.get("secs", 0.0) for r in roles.values()), default=0.0)
    if secs <= 0:
        return None
    bk = Bucket(t)
    e = bk.e
    prod = out.get("solar_wh", 0.0)
    e["inverter_wh"] = prod
    e["import_wh"], e["export_wh"] = g.get("import_wh", 0.0), g.get("export_wh", 0.0)
    e["charge_wh"], e["discharge_wh"] = b.get("charge_wh", 0.0), b.get("discharge_wh", 0.0)
    e["solar_wh"] = max(0.0, prod + e["charge_wh"] - e["discharge_wh"])
    if g:  # house use needs the grid side; without it it stays unknown (0)
        e["home_wh"] = max(0.0, prod + e["import_wh"] - e["export_wh"])
    bk.n = 1
    bk.secs = bk.metered_secs = min(float(BUCKET), secs)
    w = 3600 / bk.secs  # Wh in this bucket -> average W
    vals = {"pv": e["solar_wh"] * w if out else None, "ac_power": out.get("pv"), "grid": g.get("grid"),
            "soe": b.get("soe"), "load": e["home_wh"] * w if g else None,
            "battery": (e["charge_wh"] - e["discharge_wh"]) * w if b else None}  # + = charging
    bk.add_values({k: v for k, v in vals.items() if v is not None})
    return bk


# --------------------------------------------------------------------------- the store
class Store:
    COMMIT_EVERY = 30.0  # s - raw samples are written in batches (kind to SD cards)

    def __init__(self, path: Path, raw_days: int = 14):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.raw_days = max(1, int(raw_days))
        self.lock = threading.RLock()
        self.db = sqlite3.connect(str(self.path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.execute("PRAGMA auto_vacuum=INCREMENTAL")  # only takes effect on a new database
        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("PRAGMA synchronous=NORMAL")
        self._schema()
        self.rev: dict = defaultdict(int)  # day -> bumped on every write, for cache invalidation
        self._bucket: Bucket | None = None
        self._raw_buf: list = []
        self._last_commit = time.monotonic()
        self._prev = self._last_raw()

    def _schema(self):
        int_cols = set(POWER_FIELDS + COUNTER_FIELDS)
        scols = ", ".join(f"{f} {'INTEGER' if f in int_cols else 'REAL'}" for f in SAMPLE_FIELDS[1:])
        rcols = ", ".join(f"{c} REAL" for c in ROLLUP_COLS[6:])
        with self.db:
            self.db.execute(f"CREATE TABLE IF NOT EXISTS samples (t REAL PRIMARY KEY, {scols}) WITHOUT ROWID")
            self.db.execute(f"""CREATE TABLE IF NOT EXISTS rollup_5m (t INTEGER PRIMARY KEY, day TEXT NOT NULL,
                n INTEGER NOT NULL DEFAULT 0, secs REAL NOT NULL DEFAULT 0, fill_secs REAL NOT NULL DEFAULT 0,
                metered_secs REAL NOT NULL DEFAULT 0, {rcols})""")
            self.db.execute("CREATE INDEX IF NOT EXISTS rollup_day ON rollup_5m(day)")
            self.db.execute("CREATE TABLE IF NOT EXISTS meta (k TEXT PRIMARY KEY, v TEXT)")
            # history imported from the SolarEdge portal: per device role, and the rollups built from it
            self.db.execute("""CREATE TABLE IF NOT EXISTS portal_5m (t INTEGER NOT NULL, role TEXT NOT NULL,
                data TEXT NOT NULL, PRIMARY KEY (t, role)) WITHOUT ROWID""")
            self.db.execute("CREATE TABLE IF NOT EXISTS portal_owned (t INTEGER PRIMARY KEY)")
            # garage inverter (display only): 5-minute register averages and energy, as JSON
            self.db.execute("""CREATE TABLE IF NOT EXISTS garage_5m (t INTEGER PRIMARY KEY, day TEXT NOT NULL,
                n INTEGER NOT NULL, secs REAL NOT NULL, data TEXT NOT NULL)""")
            # columns added by later versions
            for table, cols, typ in (("samples", SAMPLE_FIELDS, None), ("rollup_5m", ROLLUP_COLS, "REAL")):
                have = {r[1] for r in self.db.execute(f"PRAGMA table_info({table})")}
                for c in cols:
                    if c not in have:
                        t = typ or ("INTEGER" if c in int_cols else "REAL")
                        self.db.execute(f"ALTER TABLE {table} ADD COLUMN {c} {t}")
            self.db.execute("INSERT OR IGNORE INTO meta VALUES ('schema', '1')")

    def _last_raw(self):
        r = self.db.execute("SELECT * FROM samples ORDER BY t DESC LIMIT 1").fetchone()
        return dict(r) if r else None

    # ---- writing
    def add_sample(self, s: dict, raw: bool = True):
        """Log one poll. ``s`` has SAMPLE_FIELDS (missing = unknown)."""
        with self.lock:
            t = s["t"]
            prev = self._prev
            if prev and t <= prev["t"]:
                return
            bt = int(t // BUCKET) * BUCKET
            if self._bucket is not None and self._bucket.t != bt:
                self._flush_bucket()
            if self._bucket is None:
                self._bucket = Bucket(bt)
            if prev:
                step = energy_step(prev, s)
                if step:
                    e, dt, metered, counted = step
                    if dt <= MAX_GAP:
                        self._bucket.add_energy(e, dt, metered)
                    elif counted:  # only counters bridge a gap; without them the gap stays a gap
                        self._spread(prev["t"], t, e, metered)
            self._bucket.add_values(s)
            self._prev = s
            if raw:
                self._raw_buf.append(s)
                if time.monotonic() - self._last_commit >= self.COMMIT_EVERY:
                    self._commit_raw()

    def _spread(self, t0, t1, e, metered):
        """Spread a gap's metered energy evenly over the 5-minute buckets it spans."""
        span = t1 - t0
        b = int(t0 // BUCKET) * BUCKET
        while b < t1:
            overlap = min(b + BUCKET, t1) - max(b, t0)
            if overlap > 0:
                part = {k: v * overlap / span for k, v in e.items()}
                if b == self._bucket.t:
                    self._bucket.add_energy(part, overlap, metered, fill=True)
                else:
                    gb = Bucket(b)
                    gb.add_energy(part, overlap, metered, fill=True)
                    self._write_bucket(gb)
            b += BUCKET

    def _write_bucket(self, b: Bucket):
        old = self.db.execute("SELECT * FROM rollup_5m WHERE t=?", (b.t,)).fetchone()
        if old:  # e.g. restarted within the same 5 minutes, or a gap fill landing on a logged bucket
            b.merge(Bucket.from_row(old))
        r = b.row()
        self.db.execute(f"INSERT OR REPLACE INTO rollup_5m ({','.join(ROLLUP_COLS)}) VALUES ({','.join('?' * len(ROLLUP_COLS))})",
                        [r[c] for c in ROLLUP_COLS])
        self.rev[r["day"]] += 1

    def _flush_bucket(self):
        if self._bucket is not None:
            self._write_bucket(self._bucket)
            self._bucket = None
        self._commit_raw()

    def _commit_raw(self):
        if self._raw_buf:
            ints = set(POWER_FIELDS + COUNTER_FIELDS)
            rows = [[(round(s[f]) if f in ints else round(s[f], 3)) if s.get(f) is not None else None
                     for f in SAMPLE_FIELDS] for s in self._raw_buf]
            rows = [[s["t"]] + r[1:] for s, r in zip(self._raw_buf, rows)]
            self.db.executemany(f"INSERT OR IGNORE INTO samples ({','.join(SAMPLE_FIELDS)}) "
                                f"VALUES ({','.join('?' * len(SAMPLE_FIELDS))})", rows)
            self._raw_buf = []
        self.db.commit()
        self._last_commit = time.monotonic()

    def flush(self):
        """Write everything, including the unfinished 5-minute bucket (merged again on the next flush)."""
        with self.lock:
            self._flush_bucket()

    def close(self):
        with self.lock:
            try:
                self._flush_bucket()
            finally:
                self.db.close()

    def reset_continuity(self):
        """Forget the previous sample (connection switched to another inverter: its counters are unrelated)."""
        with self.lock:
            self._prev = None

    def import_portal(self, parts: dict) -> dict:
        """Store portal history ``{(bucket t, role): {field: value, "secs": s}}`` and rebuild those rollups.

        A 5-minute bucket the dashboard logged itself is never touched; buckets built from earlier
        imports are rebuilt from every role imported so far (so grid, solar and battery can come
        from separate uploads).
        """
        with self.lock:
            now_bucket = int(time.time() // BUCKET) * BUCKET
            if self._bucket is not None:
                now_bucket = min(now_bucket, self._bucket.t)
            parts = {k: v for k, v in parts.items() if k[0] < now_bucket}
            ts = sorted({t for t, _ in parts})
            if not ts:
                return {"written": 0, "skipped": 0, "days": []}
            owned = {r[0] for r in self.db.execute("SELECT t FROM portal_owned WHERE t BETWEEN ? AND ?", (ts[0], ts[-1]))}
            logged = {r[0] for r in self.db.execute("SELECT t FROM rollup_5m WHERE t BETWEEN ? AND ?", (ts[0], ts[-1]))} - owned
            self.db.executemany("INSERT OR REPLACE INTO portal_5m VALUES (?, ?, ?)",
                                [(t, role, json.dumps(v)) for (t, role), v in parts.items()])
            todo = [t for t in ts if t not in logged]
            written, days = 0, set()
            for t in todo:
                roles = {r[0]: json.loads(r[1]) for r in self.db.execute("SELECT role, data FROM portal_5m WHERE t=?", (t,))}
                b = _portal_bucket(t, roles)
                if b is None:
                    continue
                r = b.row()
                self.db.execute(f"INSERT OR REPLACE INTO rollup_5m ({','.join(ROLLUP_COLS)}) VALUES "
                                f"({','.join('?' * len(ROLLUP_COLS))})", [r[c] for c in ROLLUP_COLS])
                self.db.execute("INSERT OR IGNORE INTO portal_owned VALUES (?)", (t,))
                self.rev[r["day"]] += 1
                days.add(r["day"])
                written += 1
            self.db.commit()
        log.warning("HISTORY imported from portal: %d 5-minute buckets on %d days (%d already logged, kept)",
                    written, len(days), len(ts) - len(todo))
        return {"written": written, "skipped": len(ts) - len(todo), "days": sorted(days)}

    # ---- backup / restore (move the history to another machine)
    def backup_to(self, dest: Path):
        """Write a consistent copy of the whole database to ``dest`` (SQLite online backup)."""
        self.flush()
        out = sqlite3.connect(str(dest))
        try:
            with self.lock:
                self.db.backup(out)
        finally:
            out.close()

    def restore_from(self, src: Path) -> dict:
        """Merge the history in another dashboard database into this one.

        A 5-minute bucket present in both keeps the copy that covers more of those 5 minutes, so
        restoring the same backup twice changes nothing. Raw samples and imported portal readings
        are added where missing. The bucket being filled right now is never touched.
        """
        src = Path(src)
        try:
            chk = sqlite3.connect(f"file:{src}?mode=ro", uri=True)
            try:
                tables = {r[0] for r in chk.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            finally:
                chk.close()
        except sqlite3.DatabaseError as e:
            raise ValueError(f"not a dashboard history database ({e})") from None
        if "rollup_5m" not in tables:
            raise ValueError("not a dashboard history database (no rollup_5m table)")

        with self.lock:
            now_bucket = int(time.time() // BUCKET) * BUCKET
            if self._bucket is not None:
                now_bucket = min(now_bucket, self._bucket.t)
            self._flush_bucket()
            self.db.execute("ATTACH DATABASE ? AS bk", (str(src),))
            try:
                def cols(table):
                    mine = [r[1] for r in self.db.execute(f"PRAGMA main.table_info({table})")]
                    theirs = {r[1] for r in self.db.execute(f"PRAGMA bk.table_info({table})")}
                    return ",".join(c for c in mine if c in theirs)

                rc = cols("rollup_5m")
                # buckets the backup has and we lack, or where the backup's copy covers more time
                self.db.execute("""CREATE TEMP TABLE IF NOT EXISTS restore_t (t INTEGER PRIMARY KEY)""")
                self.db.execute("DELETE FROM temp.restore_t")
                self.db.execute("""INSERT INTO temp.restore_t SELECT b.t FROM bk.rollup_5m b
                                   LEFT JOIN main.rollup_5m m ON m.t = b.t
                                   WHERE b.t < ? AND (m.t IS NULL OR b.secs > m.secs + 1)""", (now_bucket,))
                days = [r[0] for r in self.db.execute(
                    "SELECT DISTINCT day FROM bk.rollup_5m WHERE t IN (SELECT t FROM temp.restore_t)")]
                buckets = self.db.execute(f"""INSERT OR REPLACE INTO main.rollup_5m ({rc})
                    SELECT {rc} FROM bk.rollup_5m WHERE t IN (SELECT t FROM temp.restore_t)""").rowcount
                # whether a restored bucket came from a portal import travels with it
                self.db.execute("DELETE FROM main.portal_owned WHERE t IN (SELECT t FROM temp.restore_t)")
                raw = portal = 0
                if "portal_owned" in tables:
                    self.db.execute("""INSERT OR IGNORE INTO main.portal_owned SELECT t FROM bk.portal_owned
                                       WHERE t IN (SELECT t FROM temp.restore_t)""")
                if "portal_5m" in tables:
                    portal = self.db.execute("INSERT OR IGNORE INTO main.portal_5m (t, role, data) "
                                             "SELECT t, role, data FROM bk.portal_5m").rowcount
                if "samples" in tables:
                    sc = cols("samples")
                    raw = self.db.execute(f"INSERT OR IGNORE INTO main.samples ({sc}) SELECT {sc} FROM bk.samples "
                                          "WHERE t >= ? AND t < ?",
                                          (time.time() - self.raw_days * 86400, now_bucket)).rowcount
                if "garage_5m" in tables:
                    self.db.execute("INSERT OR IGNORE INTO main.garage_5m (t, day, n, secs, data) "
                                    "SELECT t, day, n, secs, data FROM bk.garage_5m WHERE t < ?", (now_bucket,))
                if "meta" in tables:  # old CSV logs already imported there: don't import them again
                    self.db.execute("INSERT OR IGNORE INTO main.meta SELECT k, v FROM bk.meta WHERE k LIKE 'csv:%'")
                self.db.commit()
            except Exception:
                self.db.rollback()
                raise
            finally:
                self.db.execute("DROP TABLE IF EXISTS temp.restore_t")
                self.db.execute("DETACH DATABASE bk")
            for d in days:
                self.rev[d] += 1
            first = self.db.execute("SELECT MIN(day), MAX(day) FROM rollup_5m").fetchone()
        log.warning("HISTORY restored from backup: %d 5-minute buckets on %d days, %d raw samples", buckets, len(days), raw)
        return {"buckets": buckets, "days": len(days), "raw_samples": raw, "portal_readings": portal,
                "first_day": first[0], "last_day": first[1]}

    # ---- garage inverter (display only, never part of the import/export or bill maths)
    GARAGE_ENERGY = ("pv_wh", "load_wh", "batt_chg_wh", "batt_dis_wh")

    def garage_write(self, t: int, n: int, secs: float, data: dict):
        with self.lock:
            self.db.execute("INSERT OR REPLACE INTO garage_5m VALUES (?, ?, ?, ?, ?)",
                            (t, day_of(t), n, secs, json.dumps(data, separators=(",", ":"))))
            self.db.commit()

    def garage_days(self, d0: str, d1: str) -> list[dict]:
        """Per-day garage energy (Wh) and coverage for days d0..d1 (inclusive)."""
        out: dict[str, dict] = {}
        with self.lock:
            rows = self.db.execute("SELECT day, secs, data FROM garage_5m WHERE day BETWEEN ? AND ? ORDER BY t", (d0, d1)).fetchall()
        for day, secs, data in rows:
            d = out.setdefault(day, {"day": day, "secs": 0.0, **{k: 0.0 for k in self.GARAGE_ENERGY}})
            d["secs"] += secs
            j = json.loads(data)
            for k in self.GARAGE_ENERGY:
                d[k] += j.get(k) or 0
        return [{**d, **{k: round(d[k], 1) for k in (*self.GARAGE_ENERGY, "secs")}} for d in out.values()]

    def garage_totals(self, d0: str, d1: str) -> dict:
        tot = {k: 0.0 for k in self.GARAGE_ENERGY}
        for d in self.garage_days(d0, d1):
            for k in self.GARAGE_ENERGY:
                tot[k] += d[k]
        return {k: round(v, 1) for k, v in tot.items()}

    def garage_series(self, start: float, end: float) -> list[dict]:
        with self.lock:
            rows = self.db.execute("SELECT t, data FROM garage_5m WHERE t >= ? AND t < ? ORDER BY t", (int(start), end)).fetchall()
        return [{"t": t, **json.loads(d)} for t, d in rows]

    def portal_summary(self) -> dict:
        with self.lock:
            r = self.db.execute("SELECT COUNT(*), MIN(t), MAX(t) FROM portal_owned").fetchone()
            roles = [x[0] for x in self.db.execute("SELECT DISTINCT role FROM portal_5m")]
        return {"buckets": r[0], "first_day": day_of(r[1]) if r[1] else None,
                "last_day": day_of(r[2]) if r[2] else None, "roles": sorted(roles)}

    def housekeep(self):
        cutoff = time.time() - self.raw_days * 86400
        with self.lock:
            n = self.db.execute("DELETE FROM samples WHERE t < ?", (cutoff,)).rowcount
            self.db.commit()
            self.db.execute("PRAGMA incremental_vacuum")
        if n:
            log.info("history: deleted %d raw samples older than %d days", n, self.raw_days)

    # ---- reading
    def _with_current(self, rows: list[dict], test) -> list[dict]:
        b = self._bucket
        if b is None or not test(b.t):
            return rows
        if rows and rows[-1]["t"] == b.t:  # same bucket already partly on disk
            merged = Bucket.from_row(rows[-1])
            merged.merge(b)
            rows[-1] = merged.row()
        else:
            rows.append(b.row())
        return rows

    def rows(self, start: float, end: float) -> list[dict]:
        """5-minute rollups with bucket start in [start, end), including the one being filled now."""
        with self.lock:
            rows = [dict(r) for r in self.db.execute(
                "SELECT * FROM rollup_5m WHERE t >= ? AND t < ? ORDER BY t", (int(start), end))]
            return self._with_current(rows, lambda t: start <= t < end)

    def day_rows(self, day: str) -> list[dict]:
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM rollup_5m WHERE day=? ORDER BY t", (day,))]
            return self._with_current(rows, lambda t: day_of(t) == day)

    def raw(self, start: float, end: float | None = None) -> list[dict]:
        end = end or time.time() + 1
        with self.lock:
            rows = [dict(r) for r in self.db.execute("SELECT * FROM samples WHERE t >= ? AND t < ? ORDER BY t",
                                                     (start, end))]
            rows += [dict(s) for s in self._raw_buf if start <= s["t"] < end]
            return rows

    def days(self) -> list[str]:
        with self.lock:
            days = [r[0] for r in self.db.execute("SELECT DISTINCT day FROM rollup_5m ORDER BY day")]
            if self._bucket is not None and day_of(self._bucket.t) not in days[-1:]:
                days.append(day_of(self._bucket.t))
            return days

    def first_day(self) -> str | None:
        with self.lock:
            r = self.db.execute("SELECT MIN(day) FROM rollup_5m").fetchone()[0]
            return r or (day_of(self._bucket.t) if self._bucket else None)

    def stats(self) -> dict:
        with self.lock:
            q = lambda s: self.db.execute(s).fetchone()[0]  # noqa: E731
            return {"raw_samples": q("SELECT COUNT(*) FROM samples"), "rollups": q("SELECT COUNT(*) FROM rollup_5m"),
                    "first_day": self.first_day(), "raw_days": self.raw_days,
                    "size_mb": round(self.path.stat().st_size / 1e6, 1) if self.path.exists() else 0}

    # ---- one-time import of the CSV logs written by earlier versions
    def import_csv_dir(self, folder: Path) -> int:
        folder = Path(folder)
        if not folder.is_dir():
            return 0
        files = sorted((m.group(1), f) for f in folder.iterdir() if (m := DAY_CSV_RE.match(f.name)))
        with self.lock:
            done = {r[0] for r in self.db.execute("SELECT k FROM meta WHERE k LIKE 'csv:%'")}
            todo = [(d, f) for d, f in files if f"csv:{d}" not in done]
            if not todo:
                return 0
            self._flush_bucket()
            keep_raw_from = time.time() - self.raw_days * 86400
            saved_prev, self._prev = self._prev, None
            imported = 0
            for day, f in todo:
                if self.db.execute("SELECT 1 FROM rollup_5m WHERE day=? AND n > 0 LIMIT 1", (day,)).fetchone():
                    log.info("history: %s already has data, not importing %s", day, f.name)
                else:
                    try:
                        imported += self._import_csv(f, keep_raw_from)
                    except (OSError, EOFError, gzip.BadGzipFile, csv.Error) as e:
                        log.warning("history: could not import %s: %s", f.name, e)
                        continue
                    finally:
                        self._flush_bucket()
                self.db.execute("INSERT OR REPLACE INTO meta VALUES (?, ?)", (f"csv:{day}", f.name))
            self.db.commit()
            latest = self._last_raw()
            self._prev = saved_prev if saved_prev and (not latest or saved_prev["t"] >= latest["t"]) else latest
            self._bucket = None
        log.info("history: imported %d samples from %d CSV log(s) in %s", imported, len(todo), folder)
        return imported

    def _import_csv(self, f: Path, keep_raw_from: float) -> int:
        opener = gzip.open(f, "rt", newline="") if f.suffix == ".gz" else f.open(newline="")
        n = 0
        with opener as fh:
            for row in csv.DictReader(fh):
                s = {}
                try:
                    for k in SAMPLE_FIELDS:
                        v = row.get(k)
                        s[k] = float(v) if v not in (None, "") else None
                except ValueError:
                    continue
                if not s.get("t"):
                    continue
                for k in COUNTER_FIELDS:  # older logs wrote 0 for "no counter"
                    if not s.get(k):
                        s[k] = None
                self.add_sample(s, raw=s["t"] >= keep_raw_from)
                n += 1
        return n
