# SolarEdge Modbus Dashboard

A self-hosted web dashboard for SolarEdge inverters. It reads live telemetry over **Modbus TCP** and shows it as a power-flow diagram and live charts. It keeps a permanent, meter-accurate history with day / week / month / year views, electricity costs and savings (flat, time-of-use, net metering or net billing), and performance figures. It also lets you view and change the inverter's grid-control settings.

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
- [History, costs and performance](#history-costs-and-performance)
- [Changing inverter settings](#changing-inverter-settings)
- [Configuration reference](#configuration-reference)
- [Data and files](#data-and-files)
- [Backup, restore and moving to a Raspberry Pi](#backup-restore-and-moving-to-a-raspberry-pi)
- [Garage inverter (Sumry with a Wi-Fi dongle)](#garage-inverter-sumry-with-a-wi-fi-dongle)
- [Troubleshooting](#troubleshooting)
- [Testing without an inverter](#testing-without-an-inverter)
- [HTTP API](#http-api)
- [Project layout](#project-layout)

---

## Features

- **Live power flow** between solar, battery, home and grid, updated every 3 seconds.
- **Charts** of solar, home use, grid and battery for the last 15 minutes to 30 days, with hover tooltips.
- **Today's totals:** solar, home use, import, export, battery in/out, self-consumption, self-sufficiency, and money saved today.
- **History tab:** step through any day, week, month, year or your whole history. Energy bars, power curves, a calendar heatmap of daily production, comparison with the previous period or the same period last year, electrical detail (voltage, frequency, power factor, temperature, efficiency) and CSV export.
- **Metered energy:** totals come from the inverter's, meters' and battery's own lifetime counters, so they match your utility meter and survive gaps in polling.
- **Costs & savings:** enter what your utility charges (flat or time-of-use, with seasons and weekday/weekend periods) and how it credits exports (net metering with optional net-surplus true-up, net billing with a flat or TOU export rate, or no credit).
- **Performance:** specific yield (kWh/kWp), capacity factor, peak output, inverter efficiency, best day and data coverage.
- **Inverter detail:** AC/DC power, voltage, current, frequency, power factor, temperature, status and lifetime energy.
- **Meter detail** for each SolarEdge energy meter (production, grid import/export, consumption), including per-phase readings.
- **Battery** state of charge. Battery power is estimated where the inverter doesn't report it directly.
- **Current settings:** every configuration register the inverter exposes (SunSpec IEEE 1547 models 701–713), grouped and explained, with an option to show the raw registers.
- **Inverter controls:** output power limit, fixed power factor, reactive power and grid connection. Every change is confirmed before it is written and read back afterwards.
- **Register reader** for looking at any Modbus register directly.
- Dark and light themes. Connection settings, meter roles and rates are saved between restarts.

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
6. **Site & electricity rates** (optional, but needed for costs and yield): enter the system size in kWp and your utility's rates. See [Electricity rates](#electricity-rates).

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
- **Today:** energy totals since midnight (and, once rates are set, money saved and today's energy bill). If nothing was logged before some time today, the panel says *"since HH:MM"*.
- **Charts:** choose 15m / 1h / 6h / 24h for live detail, or 7d / 30d to look back (5-minute averages). Hover for exact values, and click legend items to hide or show a series.
- The Grid tile shows the current rate period and price when time-of-use rates are set.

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

## History, costs and performance

### The History tab

| Control | What it does |
|---|---|
| **Day / Week / Month / Bill / Year / Lifetime** | The period to show. Weeks run Monday–Sunday. **Bill** follows your own bill dates (see *Bill dates* below). |
| **‹ date ›** | Step to the previous / next period (or press ← / →). Click the date to pick any day. **Today** jumps back. |
| **Comparison** | *vs previous period* or *vs same period last year*. Adds % changes to the tiles and a cumulative chart (solar, home, import, export or savings) of both periods. |
| **Export CSV** | Downloads the period at 5-minute, daily, monthly, yearly or per-bill resolution: total used, produced, imported and exported kWh, import and export per time-of-use period, costs and averages. The per-bill file adds billed and banked kWh and the bank after each bill. |

What each view shows:

- **Tiles:** total used (self-generated + imported), produced, imported, exported, self-sufficiency (and self-consumption), and savings or the bill.
- **Bill:** one utility bill, with imported, exported, billed and banked kWh per time-of-use period, the service charge and the total. The Overview shows the same table for the bill that is running now.
- **Day:** the power curve (5-minute averages) and the battery's state of energy with its min–max band.
- **Week / Month:** one bar per day. **Year:** one bar per month, plus a calendar heatmap of daily solar production. **Lifetime:** monthly bars (yearly after three years). Switch the bars between **Energy**, **Savings**, **Net bill** and **Yield**. With bill dates set, Net bill shows one bar per bill in the Year and Lifetime views and is off in the others. Click a bar or heatmap cell to open that day or month.
- **Import older history:** in *Settings → Site & electricity rates*, upload CSV exports from the SolarEdge monitoring site (*Analysis* → export, at 5-minute, 15-minute or hourly resolution). The dashboard recognises the grid meter, production meter, inverter and battery, and you can change the guess before importing. Devices can come in separate files and be uploaded at different times. 5-minute slots the dashboard logged itself are never overwritten, and uploading a file twice changes nothing. Daily exports are refused because they can't be split into TOU periods. Until the battery is imported, solar for those dates includes what the battery gave back. House use, import, export and the bill check don't need the battery.
- **Bill check:** pick the From/To dates on your utility bill and press Calculate. For each TOU period you get kWh imported, kWh exported, net kWh (import − export in that period only) and its cost. You also get the prorated service charge and the total cost, to compare with the bill. The range is treated as one bill, and kWh banked before it are used first. With bill dates set it starts on your last closed bill. Taxes and fees are not included.
- **Cost & savings:** what the house would have paid without solar, the import cost, the export credit, any net-surplus true-up, fixed charges, the net bill, and a per-rate-period breakdown for time-of-use plans.
- **Performance:** specific yield (kWh per kWp), capacity factor, peak solar (also as % of kWp), peak import, inverter efficiency, best day, battery range, maximum inverter temperature, data coverage and how much came from meter counters.
- **Electrical detail** (day, week, month): AC and grid voltage, frequency, power factor, reactive and apparent power, DC voltage, inverter temperature and efficiency, as averages with min–max bands.
- **Table:** every hour (day view), day, month or year as numbers.

### How energy is measured

The inverter, meters and (most) batteries keep lifetime energy counters. The energy for each 5-minute interval is the counters' increase, so totals match your utility meter. Power readings are only integrated when no counter exists (for example a battery that reports state of charge only).

If the dashboard misses readings (network outage, restart, the computer was off) the counters keep counting. When polling resumes, the energy from the gap is spread evenly over it and marked as *filled* (Performance → Data coverage). Gaps without counters on both sides stay empty. Gaps longer than 7 days, and counters that jump backwards (meter replaced), are ignored.

How each total is calculated:

| Total | From counters | Fallback |
|---|---|---|
| Grid import / export | grid meter import / export counters | grid power |
| Battery in / out | battery lifetime charged / discharged | battery power |
| Solar | inverter output (+ battery charged − discharged for a DC battery) | PV power |
| Home use | inverter output + import − export | home power |

### Electricity rates

**Settings → Site & electricity rates**:

- **System size (DC)** in kWp, for yield and capacity factor.
- **Fixed daily charge**: a connection fee per day. Part of the bill, not of the savings.
- **What you pay:** a **flat rate**, or **time of use**: a base rate plus periods with a name, rate, days (every day / weekdays / weekends), start and end time (may cross midnight), and optionally the months they apply in (e.g. a summer peak). The first matching period wins.
- **What you get for exports:**
  - **Net metering**: every exported kWh is credited at the import rate in effect at that moment (TOU-aware, 1:1 retail). Optionally set a **net surplus rate** and a **netting period** (monthly or annual true-up): export beyond what you imported in that period is re-valued at the surplus rate.
    - **1:1 kWh netting per rate period** (checkbox): every kWh exported cancels one kWh imported *in the same TOU period only*. Peak export offsets Peak import, Off-peak offsets Off-peak, Base offsets Base, totalled over the netting period. Export beyond a period's own import can't offset any other period. It earns the net surplus rate, or nothing if none is set. With a flat rate this is plain kWh-for-kWh netting.
    - **Each bill, bank excess kWh** (netting period): each bill is settled on its own, and export left over after that bill's import goes into a kWh bank that offsets import in *later* bills. Bills are calendar months until you enter your bill dates. With per-period netting there is one bank per TOU period (banked Peak kWh only pay for Peak). Banked kWh don't expire and earn nothing. The History cost card shows the bank balance.
  - **Net billing**: exports earn a separate export rate, flat or with its own time-of-use periods (avoided-cost, NEM 3.0, feed-in tariffs).
  - **No credit**: exports earn nothing.

Costs are calculated from the stored energy, so changing the rates re-prices all history.

- **Savings** = what your home use would have cost at your import rates − (import cost − export credit). It covers solar and battery together, including battery time-shifting on TOU plans.
- **Utility presets**: pick one in *Settings → Site & electricity rates* and press *Fill in rates*, then Save. **LADWP R-1(B) Time of Use** fills in the 2026 High Peak / Low Peak / Base rates by season, the $12/month service charge, and per-period net metering with banked kWh. Rates change several times a year, so check them against your bill.
- **Net bill** = import cost − export credit (+ surplus true-up) + fixed charges.

Day and week views show values before the net-surplus true-up. Month and year views apply it per billing period.

If some hours have no rate (no period covers them and the base rate is empty), Settings lists them, because they would be billed at $0.

### Bill dates

**Settings → Bill dates** makes bills and the kWh bank follow your utility's dates instead of calendar months:

- Enter the start date of any bill and how many months a bill covers. The other bills are filled in: with 12 October and 2 months, bills start on 12 October, 12 December, 12 February and so on.
- A bill's last day is the day before the next one starts, so a bill "from 12 October to 12 December" covers 12 October to 11 December and no day is counted twice.
- If one bill starts a few days early or late, correct its date in the list. The bills after it keep their usual date.
- If your bill shows kWh already banked, enter them for the bill that starts with that balance. It replaces the calculated bank from there on.

Export is netted and banked once per bill, so day, week and month views show energy and import cost, and the net cost is in the **Bill**, **Year** and **Lifetime** views. A year that begins or ends in the middle of a bill has no net bill total.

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
| `--config PATH` | `./config.json` | Where connection, meter roles, battery capacity, system size and rates are stored. |
| `--data-dir PATH` | `./data` | Where `history.db` is stored. |
| `--raw-days N` | `14` | Keep the raw 3-second samples this many days (env `SE_RAW_DAYS`; `--retention-days` / `SE_RETENTION_DAYS` still work). The 5-minute history and all energy totals are kept forever. |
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
| `SE_RAW_DAYS` | `--raw-days` |
| `TZ` | Time zone used for "today" and overnight capacity learning (Docker). |

### `config.json`

Written by the Settings tab. You normally don't edit it by hand. `config.example.json` shows every key, including a time-of-use tariff with net metering. `config.json` is ignored by git because it holds your inverter's address and meter serials.

---

## Data and files

| Path (Python) | Path (Docker) | Contents |
|---|---|---|
| `config.json` | `docker-data/config.json` | Connection, meter roles, battery capacity, system size, rates. |
| `data/history.db` | `docker-data/history/history.db` | SQLite history (see below). |

`history.db` has two tables:

- **`samples`**: one row per poll (~3 s) with the power flow, the electrical detail and the lifetime counters. Kept for `--raw-days` (default 14 days). Used for the live 24 h chart.
- **`rollup_5m`**: one row per 5 minutes, **kept forever**. It holds metered energy (solar, home, import, export, battery in/out, inverter output) plus the average, minimum and maximum of every reading. All History views, costs and exports come from here.

Size: about 4.5 MB per day of raw samples (≈ 65 MB at the default 14 days, a rolling window) plus about 55–60 MB per year of 5-minute history.

The database is written in batches every 30 s (and every 5 minutes for the rollups) to go easy on SD cards. It can be opened with any SQLite tool (`sqlite3 data/history.db`). To back it up while the dashboard runs, use **Download backup** (next section) or `sqlite3 data/history.db ".backup backup.db"`.

**Upgrading from the CSV version:** on first start, the daily `YYYY-MM-DD.csv` / `.csv.gz` logs in the data folder are imported into `history.db` automatically (once). Older logs have no counter columns, so their totals come from power readings. Afterwards the CSV files and `baseline.json` are no longer used and can be deleted or archived.

---

## Garage inverter (Sumry with a Wi-Fi dongle)

A second, independent inverter can be shown on the **Garage** tab. Supported: Sumry / PowMr-family inverters (tested with a Sumry ECO-LV 3.6KW PLUS) fitted with the Siseli **Plug-RWB1** Wi-Fi dongle, the one used by the *Sun house* and *Solar of Things* apps. The tab shows:

- **Now:** solar, garage use, battery, grid input, output and temperature.
- **Today:** solar, use, battery charged and discharged (kWh).
- **Last 30 days:** a table of the same totals per day.
- **All readings:** every register the inverter returns.

It is **display only**. The garage is not added to the total used, import, export, cost or bill figures. The Overview has a separate graph, *Solar from both systems*, that stacks SolarEdge and garage solar per day. If the garage hangs off the same utility meter, its grid use is already inside the SolarEdge grid meter's readings.

**No vendor cloud.** Out of the box the dongle reports to Siseli's servers: an HTTP check-in at `dtu.access.solar.siseli.com` (port 80), then unencrypted MQTT to a broker in Hong Kong. The dashboard plays both parts locally, and the dongle never needs the internet. The Sun house app then only works over Bluetooth.

**Raspberry Pi, the easy way (recommended):** let the Pi's own Wi-Fi be the dongle's network, while the Pi's Ethernet port stays on your LAN. From the repository folder on the Pi:

```bash
sudo ./setup.sh            # SSID/PASS/IFACE/COUNTRY can be overridden: sudo IFACE=wlan1 ./setup.sh
```

It creates the hotspot `G-Solar` (WPA2, 2.4 GHz), on which the Pi is always `10.42.0.1`. Then it:

- points the dongle's cloud names at the Pi, and sends its port-80 traffic to the dashboard even if it uses a hard-coded IP;
- blocks that network from your LAN and the internet;
- writes `docker-compose.override.yml`, which turns on the garage receiver and adds a write token, and starts the dashboard.

Then set the dongle's Wi-Fi to `G-Solar` in the Sun house app over Bluetooth. `sudo ./setup.sh --remove` undoes it all. The built-in Wi-Fi of a Pi 3B+, 4, 5 or Zero 2 W can run the hotspot. Use a USB Wi-Fi adapter (`IFACE=wlan1`) only if the garage is out of range.

**Manual setup (any machine):**

1. **Start the receiver** with the address the dongle can reach this machine on:
   - Python: `python3 app.py --garage-host 192.168.1.20`. Optional settings: `--garage-http-port` (default 8081), `--garage-mqtt-port` (default 1883) and `--garage-period` (seconds between readings, default 10).
   - Docker: uncomment the `SE_GARAGE_HOST` line and the two garage ports in `docker-compose.yml`.
2. **Point the dongle at it** in your router:
   - **Option A:** add a local DNS entry `dtu.access.solar.siseli.com → <dashboard IP>`.
   - **Option B:** add a NAT rule sending the dongle's port-80 traffic to the dashboard.

   The dongle calls port 80. With Docker, the compose file maps port 80 to the receiver. Without Docker, forward port 80 to `--garage-http-port`.
3. **Block the dongle from the internet** in the router (firewall rule or parental control for its MAC address). It only needs to reach the dashboard.
4. **Power-cycle the dongle.** Within a few seconds the Garage tab shows *Connected* and readings arrive every 10 s.

The Garage tab shows a live power-flow diagram like the Overview's: solar, grid, garage and battery around the inverter. The inverter doesn't measure grid power, so the diagram estimates it as whatever the garage and battery draw beyond solar (shown with *). Below 60 W the difference counts as inverter losses, and with no AC input voltage the grid reads 0.

The live register meanings (PV, battery, load, grid) come from the community map of the PowMr protocol, and the tab marks them *unconfirmed*. The settings registers match the inverter's settings exactly. Every 5 minutes the average of every register is stored, so a corrected label also applies to the past.

---

## Backup, restore and moving to a Raspberry Pi

*Settings → Site & electricity rates → Backup & restore*:

- **Download backup** saves `solaredge-backup-YYYY-MM-DD.zip`. It holds a consistent copy of `history.db` (all 5-minute history, imported portal data and the recent 3-second samples), your `config.json` and a small `manifest.json`. It can be taken while the dashboard runs.
- **Restore** uploads such a .zip (or a bare `history.db`) and **merges** it: history the machine already has is kept, and buckets missing from it are added. Where both have the same 5 minutes, the copy that covers more of them wins, so restoring the same backup twice changes nothing. With **Also restore settings** ticked, the inverter address, meter roles, battery capacity, system size and rates are applied straight away. No restart is needed.

Scripted backups (add `-H "X-Write-Token: …"` if a token is set):

```bash
curl -fsS -o solaredge-backup.zip http://127.0.0.1:8050/api/backup
curl -fsS -F backup=@solaredge-backup.zip -F settings=1 http://127.0.0.1:8050/api/backup/restore
```

### Running on a Raspberry Pi

Any Raspberry Pi that runs Docker works (Pi 3B+, 4, 5 or Zero 2 W). Use **Raspberry Pi OS Lite, 64-bit** for the best results. The image is built from `python:3.12-slim`, which exists for ARM, so the same `docker compose` file builds on the Pi. The dashboard uses little CPU, and the database writes in batches to spare the SD card. A USB SSD is still the better choice for years of logging.

1. **Install Docker on the Pi** (official convenience script), then log out and back in:
   ```bash
   curl -fsSL https://get.docker.com | sh
   sudo usermod -aG docker $USER
   ```
2. **Get the code and start it:**
   ```bash
   git clone https://github.com/ChimneyFish/SolarEdge_Modbus.git SolarEdge && cd SolarEdge
   mkdir -p docker-data
   ```
   The Pi is usually headless, so edit `docker-compose.yml` before the first start:
   - set `ports` to `"8050:8050"` so you can open it from your PC;
   - set `SE_WRITE_TOKEN` to a secret, because anyone on the LAN can now reach it;
   - set `TZ` to your time zone;
   - leave `user: "1000:1000"`, which matches the Pi's first user (check with `id -u`).

   Then run `docker compose up -d --build` (the first build takes a few minutes on a Pi).
3. **On the old machine:** download a backup, then stop that dashboard with `docker compose down`. **The inverter accepts only one Modbus TCP client**, so two dashboards would keep knocking each other off.
4. **On the Pi:** open `http://<pi-address>:8050`, enter the write token in *Settings → Inverter controls* if you set one, then restore the backup with *Also restore settings* ticked. The Pi connects to the inverter with your old settings. Readings between stopping the old machine and the restore are not recorded, so do steps 3 and 4 back to back.

Give the Pi a fixed address (a DHCP reservation in your router), so you can always find the dashboard.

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
| **A day's totals look low in History** | Check *Data coverage* under Performance. Without meter counters, energy during gaps can't be recovered. |
| **Savings / Net bill buttons are greyed out** | Enter your rates under **Settings → Site & electricity rates**. |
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

> Use a different `--web-port`, `--config` and `--data-dir` for tests, so they never touch your real setup.

Automated tests (energy accounting, gap filling, CSV import, tariffs, API):

```bash
pip install -r requirements-dev.txt
python3 -m pytest
```

---

## HTTP API

The web page uses a small JSON API you can also use from scripts:

| Method & path | Returns / does |
|---|---|
| `GET /api/data` | Latest snapshot: inverter, meters, batteries, power flow, today and lifetime totals. |
| `GET /api/history?minutes=60&points=600` | Live chart data (≤ 24 h from memory, longer ranges from the 5-minute history). |
| `GET /api/energy?start=YYYY-MM-DD&end=YYYY-MM-DD&group=day\|month\|year` | Energy (Wh), cost, savings and performance per day/month/year, plus the range total. |
| `GET /api/series?day=YYYY-MM-DD` or `?start=&end=` (epoch s) `&points=` | 5-minute averages / min / max of every reading. |
| `GET /api/export.csv?start=&end=&res=5m\|day\|month\|year\|bill` | CSV download. |
| `GET /api/bill?start=&end=` | One bill for these dates: kWh, bank and cost per time-of-use period. |
| `GET /api/bills?start=&end=` | Every bill with a day in the range, whole, following the bill dates. |
| `GET/POST /api/billing` | Read or change the bill dates and opening bank balance. |
| `GET /api/production?days=30` | Solar per day: SolarEdge and garage side by side (never used in the bill). |
| `GET /api/daily?days=30` | Per-day totals for the last N days (kept for scripts). |
| `GET/POST /api/site` | Read or change system size and electricity rates. |
| `GET /api/storage` | History database size and range. |
| `GET /api/garage` | Garage inverter: connection, live values, today's totals, raw registers. |
| `GET /api/garage/days?start=&end=` | Garage solar, use and battery kWh per day. |
| `GET /api/garage/series?day=YYYY-MM-DD` | Garage 5-minute averages for one day. |
| `GET /api/backup` | Download a backup .zip (history.db + config.json). |
| `POST /api/backup/restore` | Multipart `backup=<file>`, `settings=1`: merge a backup into this history and optionally apply its settings. |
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
├── app.py                 # entry point (python3 app.py --help)
├── sedash/
│   ├── cli.py             # command line, wiring
│   ├── poller.py          # background polling thread, live snapshot
│   ├── energy.py          # power flow from raw readings, battery power estimate
│   ├── cycles.py          # bill dates: which days belong to which bill
│   ├── store.py           # SQLite history: raw samples, 5-minute rollups, metered energy, CSV import
│   ├── analytics.py       # day/month/year totals, costs, savings, performance
│   ├── tariff.py          # flat / time-of-use rates, net metering / net billing
│   ├── web.py             # Flask app and JSON API
│   ├── config.py          # config.json
│   ├── modbus.py          # Modbus TCP client: inverter, meters, battery, settings read/write
│   └── sunspec_models.py  # SunSpec IEEE 1547 (701–713) model definitions and decoding
├── static/
│   ├── index.html, style.css
│   └── js/                # ES modules: main, live, history, charts, settings, current, raw, util
├── tests/                 # pytest suite
├── fake_inverter.py       # inverter simulator for testing
├── config.example.json
├── requirements.txt, requirements-dev.txt
├── Dockerfile
├── docker-compose.yml
└── docker-data/           # (Docker) config + history, created on first run
```

---

*Not affiliated with or endorsed by SolarEdge Technologies. "SolarEdge" is a trademark of its owner. Use at your own risk: changing inverter settings can affect grid compliance and your warranty.*
