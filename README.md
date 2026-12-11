# SolarEdge Modbus Dashboard

A self-hosted web dashboard for SolarEdge inverters. It reads live telemetry over **Modbus TCP** and shows it as a power-flow diagram, live charts and daily totals. It also lets you view and change the inverter's grid-control settings.

It runs on your own network and talks directly to the inverter, with no cloud account or monitoring portal involved.

![Alt text](SolorEdgeDash.png)

![Python](https://img.shields.io/badge/python-3.10%2B-blue) ![Flask](https://img.shields.io/badge/flask-3.1-lightgrey) ![pymodbus](https://img.shields.io/badge/pymodbus-3.15-green) ![Docker](https://img.shields.io/badge/docker-ready-2496ED)

---

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Step 1: Enable Modbus TCP on the inverter](#step-1-enable-modbus-tcp-on-the-inverter-required)
- [Quick start (Docker)](#quick-start-docker)
- [Quick start (Python)](#quick-start-python)
- [First-time setup in the dashboard](#first-time-setup-in-the-dashboard)
- [Using the dashboard](#using-the-dashboard)
- [Changing inverter settings](#changing-inverter-settings)
- [Configuration reference](#configuration-reference)
- [Data and files](#data-and-files)
- [Troubleshooting](#troubleshooting)
- [Testing without an inverter](#testing-without-an-inverter)
- [HTTP API](#http-api)
- [Project layout](#project-layout)

---

## Features

- **Live power flow** between solar, battery, home and grid, updated every 3 seconds.
- **Charts** of solar, home use, grid and battery for the last 15 minutes, 1 hour, 6 hours or 24 hours, with hover tooltips.
- **Today's totals:** produced, consumed, imported, exported, battery charged/discharged, self-consumption and self-sufficiency.
- **Inverter detail:** AC/DC power, voltage, current, frequency, power factor, temperature, status and lifetime energy.
- **Meter detail** for each SolarEdge energy meter (production, grid import/export, consumption), including per-phase readings.
- **Battery** state of charge. Battery power is estimated where the inverter doesn't report it directly.
- **Current settings:** every configuration register the inverter exposes (SunSpec IEEE 1547 models 701–713), grouped and explained, with an option to show the raw registers.
- **Inverter controls:** output power limit, fixed power factor, reactive power and grid connection. Every change is confirmed before it is written and read back afterwards.
- **Register reader** for looking at any Modbus register directly.
- Dark and light themes. Connection settings and meter roles are saved between restarts.

---

## Requirements

| What | Notes |
|---|---|
| SolarEdge inverter | HD-Wave / SetApp-generation and older LCD models. Must be on your LAN (Ethernet or Wi-Fi). |
| **Modbus TCP enabled** on the inverter | **Off by default.** See [Step 1](#step-1-enable-modbus-tcp-on-the-inverter-required). |
| A computer on the same network | Linux, macOS, Windows or a Raspberry Pi. |
| Docker *or* Python 3.10+ | Docker is the simplest way to run it permanently. |

> [!IMPORTANT]
> **The inverter accepts only one Modbus TCP connection at a time.** Run only one copy of this dashboard, and close any other Modbus tool (Home Assistant integration, scripts, etc.) that talks to the same inverter. A second client will cause timeouts and dropped data.

---

## Step 1: Enable Modbus TCP on the inverter (required)

The dashboard cannot read anything until Modbus TCP is switched on in the inverter. This is done on site with the installer app or the inverter's own display. The menu names below are typical; they vary slightly between firmware versions.

### Inverters commissioned with SetApp (no display, most HD-Wave models)

1. Open the **SolarEdge SetApp** (mySolarEdge / SetApp on your phone) and connect to the inverter. This usually means turning the inverter's P/ON-OFF switch to **P** briefly to start its commissioning Wi-Fi.
2. Go to **Commissioning → Site Communication → Modbus TCP**.
3. Set **Modbus TCP** to **Enable**.
4. Leave the **port** at **1502** (the default) unless you need a different one.
5. Note the **device ID**. It is normally **1**.
6. Exit SetApp so the inverter returns to normal operation.

### Inverters with an LCD display

1. On the inverter, open the setup menu (refer to your inverter's manual for how to enter setup mode).
2. Go to **Communication → LAN Conf → Modbus TCP** and choose **Enable**.
3. Leave the TCP port at **1502**.
4. Exit setup mode.

### Also check

- **The inverter has a known IP address.** Give it a DHCP reservation (static lease) in your router, so its address never changes.
- **The connection is solid.** A weak Wi-Fi link to the inverter causes dropped readings. Wired Ethernet is best. The dashboard shows the link quality in its header (see [Troubleshooting](#troubleshooting)).
- **Test it** from the computer that will run the dashboard:
  ```bash
  nc -zv 192.168.1.50 1502      # replace with your inverter's IP
  ```
  `succeeded` / `open` means Modbus TCP is enabled and reachable.

---

## Quick start (Docker)

Recommended for an always-on install. The container restarts automatically and keeps its settings in `./docker-data`.

```bash
git clone <this-repo> SolarEdge
cd SolarEdge

# 1. make sure Docker is running
sudo systemctl enable --now docker

# 2. create the data folder owned by your user (the container runs as uid 1000)
mkdir -p docker-data

# 3. build and start
docker compose up -d --build
```

Open **http://127.0.0.1:8050**, then go to **Settings → Connection** and enter your inverter's IP address (see [First-time setup](#first-time-setup-in-the-dashboard)).

Everyday commands:

```bash
docker compose logs -f        # live log (also shows every settings write)
docker compose restart        # restart
docker compose down           # stop and remove the container (data in ./docker-data is kept)
docker compose up -d --build  # rebuild after updating the code
```

**Settings in `docker-compose.yml`:**

| Setting | Default | Change it to… |
|---|---|---|
| `ports` | `127.0.0.1:8050:8050` | `8050:8050` to reach the dashboard from other devices on your LAN. **Also set a write token** (below) when you do this. |
| `TZ` | `America/Los_Angeles` | Your time zone. "Today" totals reset at local midnight. |
| `SE_WRITE_TOKEN` | *(off)* | Any secret. Settings writes then require this token. |
| `user` | `1000:1000` | Your own `id -u`:`id -g` if they differ, so the container can write `./docker-data`. |

> [!TIP]
> On Linux, if the container can't reach the inverter, add `network_mode: host` to the service (and remove `ports:`). The dashboard will then listen on port 8050 of the host directly.

---

## Quick start (Python)

```bash
cd SolarEdge
python3 -m venv .venv && source .venv/bin/activate
pip install -r requirements.txt

python3 app.py                         # http://127.0.0.1:8050
# or point it at the inverter straight away:
python3 app.py --inverter 192.168.1.50 --port 1502 --unit 1
```

Stop it with **Ctrl+C**.

---

## First-time setup in the dashboard

1. Open the dashboard and go to the **Settings** tab.
2. **Connection:** enter the inverter's **IP address**, **Modbus TCP port** (`1502`) and **Unit ID** (`1`).
   - **Test** checks the connection and shows the inverter's model and serial number without saving anything.
   - **Save & connect** stores the address and starts polling.
3. **Meters & battery:** the dashboard lists every SolarEdge meter it finds, by serial number. Set each meter's role:
   - **Grid (import/export):** the meter at the utility connection. It provides home consumption and grid import/export figures.
   - **Production:** a meter on the inverter's AC output. Leave **"separate solar system"** unticked if it measures this inverter's output. Tick it only if it measures a *different* PV system.
   - **Consumption** / **Ignore**, as appropriate.
4. **Battery usable capacity** appears here if your battery doesn't report its power. It defaults to 9.7 kWh and is fine-tuned automatically overnight (see [Battery power estimate](#battery-power-estimate)).
5. Press **Save**. The Overview tab now shows correct flows.

All of this is saved in `config.json` (or `docker-data/config.json` with Docker) and reloaded on every start.

---

## Using the dashboard

### Header
- **Status pill:** the inverter's operating state (Producing, Sleeping, Fault, etc.).
- **"updated 10:42:13 · link 98%":** time of the last good reading, and the share of successful polls over the last 5 minutes. It turns amber below 90%.
- **Red banner:** contact with the inverter was lost. The values shown are the last good reading, and the dashboard retries every few seconds.

### Overview
- **Power-flow diagram:** animated lines show where power is going between solar, battery, home and grid.
- **Tiles:** solar output, home use, grid (importing / exporting) and battery charge level with charge/discharge power. Values marked **(est.)** are estimated (see below).
- **Today:** energy totals since midnight. If the dashboard started later in the day, the panel says *"since HH:MM (dashboard start)"*.
- **Charts:** choose 15m / 1h / 6h / 24h for live detail, or 7d / 30d / 60d to look back. Long ranges are averaged (about 15-minute points at 7d, hourly at 30d). Hover for exact values, and click legend items to hide or show a series.
- **Daily energy:** one bar per day for home use, solar and grid import over the last 7, 30 or 60 days, plus range totals (solar, home, import, export, self-sufficiency). Hover a day for export, battery in/out and peak solar, or click **Show table** for every day as a table. Grid import, export and home use come from the meter counters when they are available, so they stay correct even when the dashboard missed some readings. Today is drawn faded until the day is over.

### Inverter / Meter / Battery
Full live readings for each device. Meters are labelled with their role and show per-phase values. Single-phase and split-phase (120/240 V) meters are recognised automatically.

### Current settings
Every configuration value the inverter exposes, read once after connecting and again on **Refresh from inverter**.
- Settings are grouped into **Devices**, **Status & ratings**, **Power controls**, **Grid support** and **Trip limits**. Use the buttons at the top to jump between groups.
- Each card has an **On/Off** badge and a one-line explanation. Voltage, frequency and trip curves are shown as small tables.
- Unsupported fields, internal bookkeeping and unused spare curves are hidden. Tick **Show everything** to see all of them, with register addresses and raw values.
- **Filter settings…** searches by name or value.
- **Export JSON** downloads everything, which is handy for keeping a record before making changes.
- **edit** next to a value jumps to its control on the Settings tab.

### Registers
Read any holding register(s) directly, by decimal address or hex (`0x9C40`). This is for troubleshooting and exploring.

### Battery power estimate

Many SolarEdge inverters expose only the battery's **state of charge** over Modbus TCP, not its power. In that case the dashboard estimates battery power:

- It watches how fast the charge level changes, multiplied by the battery's usable capacity.
- It separates battery and solar using the inverter's DC input.
- At night all DC input is treated as battery.
- The first ~90 seconds after starting show "estimating power…" while it gathers data.
- The usable capacity is learned automatically between 22:00 and 04:00, when the battery is the only DC source, and saved to the config.
- Estimated values are marked **(est.)**. They can lag by a minute or two when clouds move quickly.

---

## Changing inverter settings

The **Settings → Inverter controls** section lists the controls your inverter accepts over Modbus TCP. They typically include:

| Control | What it does |
|---|---|
| **Output power limit** | Caps the inverter's output as a % of its rating or in watts. Use the switch to turn the limit on or off. |
| **Fixed power factor** | Holds a fixed power factor while exporting (normally set by the utility's grid profile). |
| **Reactive power setpoint** | Supplies or absorbs a fixed amount of reactive power. |
| **Grid connection** | Allows or blocks the inverter's connection to the grid. **Turning it off stops all solar and battery output.** |

How writing works:

1. Change a value. The row turns blue and **Apply** becomes active. Switches in a card's header act immediately.
2. A confirmation box shows **old → new** and the register to be written.
3. After **Write to inverter**, the value is read back and a message confirms what the inverter now reports (✓, or a warning if it differs).
4. Every write is logged to the console / `docker compose logs` with the old value, the new value and who made it.

> [!WARNING]
> Writes go straight to a grid-connected device. Grid-support and protection settings are set by your installer to meet your utility's rules. Change only what you understand, and use **Current settings → Export JSON** first to keep a record. Utility-mandated settings may be locked by the grid profile and won't change.

To prevent changes entirely, run with `--read-only`. To require a password-like token for changes, set `--write-token` / `SE_WRITE_TOKEN`. The token is then requested on the Settings tab.

> [!NOTE]
> Some SolarEdge firmware does not answer SolarEdge's own control registers (export limitation, storage control, advanced power control at `0xE000`/`0xF000`) over Modbus TCP. The dashboard detects this and says so in a note on the Current settings tab. On those units, export limits must be configured in SetApp or by your installer.

---

## Configuration reference

### Command-line options (`python3 app.py …`)

| Option | Default | Description |
|---|---|---|
| `--inverter HOST` | from config | Inverter IP/hostname (overrides `config.json`). |
| `--port N` | `1502` | Modbus TCP port. |
| `--unit N` | `1` | Modbus unit / device ID. |
| `--config PATH` | `./config.json` | Where connection, meter roles and battery capacity are stored. |
| `--data-dir PATH` | `./data` | Where daily CSV history is written. |
| `--retention-days N` | `90` | Delete history older than N days (env `SE_RETENTION_DAYS`). Keep it at 60 or more for the 60-day views. |
| `--interval SEC` | `3` | Polling interval. |
| `--listen ADDR` | `127.0.0.1` | Web server bind address. Use `0.0.0.0` for LAN access. |
| `--web-port N` | `8050` | Web server port. |
| `--read-only` | off | Disable all settings writes. |
| `--write-token TOKEN` | off | Require this token for writes. Recommended with `--listen 0.0.0.0`. |
| `--meter-invert` | off | Flip the grid meter's sign if import and export appear reversed. |

### Environment variables

| Variable | Equivalent |
|---|---|
| `SE_HOST`, `SE_PORT`, `SE_UNIT` | Inverter address, used when not set in the config or on the command line. |
| `SE_WRITE_TOKEN` | `--write-token` |
| `TZ` | Time zone used for "today" and overnight capacity learning (Docker). |

### `config.json`

Written by the Settings tab. You normally don't edit it by hand:

```json
{
  "host": "192.168.1.50",
  "port": 1502,
  "unit": 1,
  "meter_roles": { "<meter serial>": "production", "<meter serial>": "grid" },
  "production_separate": false,
  "battery_capacity_wh": 9700,
  "battery_capacity_learned": false
}
```

---

## Data and files

| Path (Python) | Path (Docker) | Contents |
|---|---|---|
| `config.json` | `docker-data/config.json` | Connection, meter roles, battery capacity. |
| `data/YYYY-MM-DD.csv` | `docker-data/history/YYYY-MM-DD.csv` | One row per poll: time, solar, load, grid, battery, state of charge, inverter AC power (W), plus the lifetime energy counters (Wh). Today and yesterday stay as plain CSV. |
| `data/YYYY-MM-DD.csv.gz` | `docker-data/history/YYYY-MM-DD.csv.gz` | Older days, gzipped automatically (about 3× smaller). |
| `data/baseline.json` | `docker-data/history/baseline.json` | Meter readings at the start of the day, used for "Today" totals. |

**Retention:** once a day the dashboard gzips logs older than yesterday and deletes logs older than `--retention-days` (default 90). At the default 3-second interval, a day is about 1 MB raw or roughly 300 KB gzipped, so 90 days takes about 25–30 MB.

The CSV files open directly in a spreadsheet. Open `.csv.gz` files with `zcat`, or decompress them with `gunzip -k`.

---

## Troubleshooting

| Symptom | Likely cause and fix |
|---|---|
| **"cannot connect" / test fails** | Modbus TCP not enabled ([Step 1](#step-1-enable-modbus-tcp-on-the-inverter-required)), wrong IP or port, or the inverter is on a different network. Check with `nc -zv <ip> 1502`. |
| **Test succeeds but the dashboard won't connect** | Another Modbus client is connected. The inverter allows only one. Stop other copies of the dashboard, scripts and Home Assistant integrations. |
| **Link % low, red banner comes and goes, "No route to host"** | A weak network link to the inverter, usually Wi-Fi. Move the access point closer, add an extender, or use Ethernet. The dashboard keeps retrying and keeps estimates through short outages. |
| **Grid shows "exporting" at night** | The grid meter's direction is reversed. Start with `--meter-invert`. |
| **Solar or home figures look doubled** | Check meter roles. The production meter should *not* be marked "separate" if it measures this inverter. |
| **Battery shows "estimating power…"** | Normal for ~90 s after starting, or after a long outage. |
| **"No writable controls are available yet"** | Settings are read shortly after connecting. Wait a few seconds and press **Reload values**. |
| **Today's totals look small** | The dashboard started part-way through the day. The panel shows "since HH:MM". |
| **Docker: permission denied writing `/data`** | `./docker-data` must be owned by the `user:` in `docker-compose.yml`. Run `sudo chown -R $(id -u):$(id -g) docker-data` and set `user` to match. |
| **Docker: "Cannot connect to the Docker daemon"** | Start it with `sudo systemctl enable --now docker`. |

---

## Testing without an inverter

`fake_inverter.py` simulates an inverter with two meters and a battery, so you can try the dashboard (including writes) safely:

```bash
python3 fake_inverter.py --port 15020 &                 # simulated inverter with a 10-minute "day"
python3 app.py --inverter 127.0.0.1 --port 15020 \
               --web-port 8051 --config /tmp/test-config.json --data-dir /tmp/test-data
```

Options: `--sun 0..1` fixes the sun level (`0` = night), `--silent-proprietary` mimics firmware that ignores SolarEdge's own registers, and `--sunspec-dump FILE` serves a saved set of real SunSpec 701–713 registers.

> Use a different `--web-port` and `--config` for tests, so they never touch your real setup.

---

## HTTP API

The web page uses a small JSON API you can also use from scripts:

| Method & path | Returns / does |
|---|---|
| `GET /api/data` | Latest snapshot: inverter, meters, batteries, power flow, today and lifetime totals. |
| `GET /api/history?minutes=60&points=600` | History for charts (up to the retention period; ranges over 24 h come from the log files). |
| `GET /api/daily?days=30` | Per-day energy totals (Wh): solar, home, import, export, battery in/out, peak PV. |
| `GET /api/current-settings` | All configuration sections (as shown on Current settings). |
| `POST /api/current-settings/refresh` | Re-read the settings from the inverter. |
| `GET /api/settings` | Writable controls and their current values. |
| `POST /api/settings/<key>` `{"value": …}` | Write a control (header `X-Write-Token` if a token is set). |
| `GET /api/raw?addr=40000&count=10` | Read raw holding registers. |
| `GET/POST /api/connection` | Read or change the inverter address. |
| `GET/POST /api/meter-config` | Read or change meter roles and battery capacity. |
| `POST /api/rediscover` | Re-scan for meters, batteries and controls. |

---

## Project layout

```
SolarEdge/
├── app.py               # web server, poller, power-flow / battery estimation, API
├── se_modbus.py         # Modbus TCP client: inverter, meters, battery, settings read/write
├── sunspec_models.py    # SunSpec IEEE 1547 (701–713) model definitions and decoding
├── static/              # web page (index.html, app.js, style.css)
├── fake_inverter.py     # inverter simulator for testing
├── requirements.txt
├── Dockerfile
├── docker-compose.yml
└── docker-data/         # (Docker) config + history, created on first run
```

---

*Not affiliated with or endorsed by SolarEdge Technologies. "SolarEdge" is a trademark of its owner. Use at your own risk: changing inverter settings can affect grid compliance and your warranty.*
