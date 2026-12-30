# ☀️ Solar of Things — Home Assistant Integration

<p align="center">
  <a href="https://github.com/Conexo-Casa/solar-of-things-ha/releases/latest">
    <img src="https://img.shields.io/github/v/release/Conexo-Casa/solar-of-things-ha?style=for-the-badge&label=Latest%20Release&color=orange" alt="Latest Release">
  </a>
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=Conexo-Casa&repository=solar-of-things-ha&category=integration">
    <img src="https://img.shields.io/badge/HA%20Marketplace-custom%20repository-41BDF5.svg?style=for-the-badge" alt="Home Assistant Marketplace">
  </a>
  <a href="https://www.home-assistant.io/">
    <img src="https://img.shields.io/badge/Home%20Assistant-2023.6%2B-41BDF5?style=for-the-badge&logo=home-assistant" alt="Home Assistant">
  </a>
  <a href="LICENSE">
    <img src="https://img.shields.io/github/license/Conexo-Casa/solar-of-things-ha?style=for-the-badge" alt="MIT License">
  </a>
</p>

<p align="center">
  <strong>Monitor and control your Siseli solar inverter directly from Home Assistant.</strong><br>
  Real-time power data · Battery management · Grid control · Energy Dashboard ready
</p>

> [!IMPORTANT]
> **Support scope.** This integration was built and is maintained for the author's
> own hardware (a Sumry 3600 inverter). It's shared publicly so others with
> compatible or similar Siseli-connected devices can use and adapt it — not as a
> commitment to support every inverter model or WiFi dongle variant sold under the
> Siseli platform. See [Support & Scope](#support--scope) below before opening an
> issue.

---

## Table of Contents

- [Overview](#overview)
- [Support & Scope](#support--scope)
- [Features](#features)
- [Sensors](#sensors)
- [Control Entities](#control-entities)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Energy Dashboard](#energy-dashboard)
- [Automation Examples](#automation-examples)
- [Dashboard Cards](#dashboard-cards)
- [Troubleshooting](#troubleshooting)
- [Contributing](#contributing)
- [Changelog](#changelog)

---

## Overview

The **Solar of Things** integration connects Home Assistant to the
[Siseli solar portal](https://solar.siseli.com) and provides:

- **Auto-discovery** of every inverter under your station — enter your Station ID once and Home Assistant finds all devices automatically.
- **10+ real-time sensors** updated every 5 minutes.
- **4 monthly summary sensors** for energy totals and solar coverage.
- **8 control entities** (sliders, dropdowns, switches) to manage battery limits, operating modes, and grid settings from HA.
- Full **Home Assistant Energy Dashboard** compatibility.
- **Multi-station support** — add the integration once per station.

> **Developed by [Conexo Casa](https://conexocasa.org)** — building accessible technology for people with neurocognitive impairments and the elderly.

---

## Support & Scope

This integration exists because the author owns a **Sumry 3600** inverter and
wanted it in Home Assistant. It's published here in case it's useful to anyone
else on the Siseli platform — not as a product with a support contract behind
it.

In practice, that means:

- **Bug fixes are best-effort**, made when the author has time, and prioritized
  toward the hardware they actually own and can test against.
- **Reports about other inverter models, WiFi dongle variants, or firmware
  families are genuinely welcome** — several real fixes in this project's
  history came directly from a detailed report (exact field names, a raw API
  capture, confirmed against real hardware). But a report alone doesn't
  guarantee a fix, especially for hardware the author has no way to verify
  against.
- **There's no SLA, no roadmap commitment, and no guarantee any specific
  device will ever be supported.**

**You're encouraged to fork this repository.** The code is MIT-licensed
specifically so you can adapt it to your own inverter, dongle, or firmware
without waiting on anyone. If you build a fix for your hardware, a pull
request back is very welcome — see [Contributing](#contributing) — but
forking and maintaining your own copy is a completely legitimate way to use
this project, not a fallback.

---

## Features

| Category | What you get |
|---|---|
| 🔍 **Auto-discovery** | Enter Station ID → HA fetches all device IDs automatically |
| 📊 **Real-time monitoring** | 10 per-device sensors, updated every 5 min |
| 📅 **Energy statistics** | Station PV for today, this month, this year and lifetime, plus monthly grid/consumption |
| 🎛️ **System control** | 8 control entities (battery limits, modes, grid switches) |
| ⚡ **Energy Dashboard** | All power and energy sensors are dashboard-ready |
| 🏠 **Multi-station** | Unlimited stations via multiple config entries |
| 🔒 **Secure auth** | User ID + Password with automatic token refresh |
| 🌏 **Timezone-aware** | Configurable `IOT-Time-Zone` header per integration |
| 🔄 **Auto-retry** | HA coordinator pattern with automatic retry on failure |

---

## Sensors

### Real-time Device Sensors
> Updated every **5 minutes** · One set per discovered device

| Entity | Unit | Device Class | Description |
|---|---|---|---|
| `{device} PV Input Power` | W | `power` | Solar panel DC input power |
| `{device} AC Output Power` | W | `power` | AC power delivered to loads |
| `{device} Battery Charging Current` | A | `current` | Current flowing into battery |
| `{device} Battery Discharge Current` | A | `current` | Current flowing out of battery |
| `{device} Battery Voltage` | V | `voltage` | Battery bank terminal voltage |
| `{device} Battery Power` | W | `power` | Net battery power (discharge − charge × voltage) |
| `{device} Battery State of Charge` | % | `battery` | Battery charge level |
| `{device} Grid Export Power` | W | `power` | Power exported to the utility grid |
| `{device} Grid Import Power` | W | `power` | Power imported from the utility grid |
| `{device} Load Power` | W | `power` | Total household / load consumption |
| `{device} PV1 Input Power` / `PV2 Input Power` | W | `power` | Per-string PV power (dual-MPPT inverters) |
| `{device} PV1 Input Voltage` / `PV2 Input Voltage` | V | `voltage` | Per-string PV voltage (dual-MPPT inverters) |
| `{device} Grid Voltage` | V | `voltage` | Grid input voltage (0 V when the grid is down) |

### Monthly Station Sensors
> Updated every **30 minutes** · Requires Station ID

| Entity | Unit | Device Class | Description |
|---|---|---|---|
| `Station {id} Monthly PV Generated` | kWh | `energy` | Total solar generation this month |
| `Station {id} Monthly Grid Import` | kWh | `energy` | Total grid import this month |
| `Station {id} Monthly Total Consumption` | kWh | `energy` | Total household consumption this month |
| `Station {id} Monthly Solar Coverage` | % | — | Percentage of consumption met by solar |
| `Station {id} Daily PV Generated` | kWh | `energy` | Solar generation today |
| `Station {id} Yearly PV Generated` | kWh | `energy` | Solar generation this calendar year |
| `Station {id} Lifetime PV Generated` | kWh | `energy` | Solar generation since the station was created |

### Extra Device Sensors (model-dependent)
> Created only for fields your inverter actually reports with a unit tag, so models that don't send them get no permanently-unknown entities.

| Entity | Unit | Description |
|---|---|---|
| `{device} Generation Power` | W | Total PV generation as reported by the inverter |
| `{device} Load Percentage` | % | Inverter load as a share of its rating |
| `{device} PV Voltage` | V | PV input voltage (single-MPPT models) |
| `{device} PV Generated Today` | kWh | Inverter's own daily PV counter |
| `{device} Solar Charging Current` | A | Solar charge controller's current into the battery (not panel current) |
| `{device} Inverter Charging Current` | A | Inverter's (AC) charging current into the battery |
| `{device} Input Voltage` / `Input Frequency` | V / Hz | AC input as the inverter labels it |
| `{device} Output Voltage` / `Output Frequency` | V / Hz | AC output |
| `{device} Inverter Temperature` / `Controller Temperature` | °C | Internal temperatures |
| `{device} Load / Battery Charged / Battery Discharged / Grid Import / Grid Export Energy` — Today, This Month, This Year, Total | kWh | Inverter's own energy counters |

---

## Control Entities

> Controls require your device firmware/account to support the settings API.
> If unresponsive, see [Troubleshooting](#troubleshooting).

### Number Entities (Sliders)

| Entity | Range | Step | Unit | Description |
|---|---|---|---|---|
| `{device} Battery Charge Limit` | 0 – 100 | 1 | % | Maximum SOC target for charging |
| `{device} Battery Discharge Limit` | 0 – 100 | 1 | % | Minimum SOC before stopping discharge |
| `{device} Grid Charge Limit` | 0 – 5000 | 100 | W | Max grid power used for battery charging |
| `{device} Max Total Charge Current` | 10 – 110 | 10 | A | Total battery charge current limit (`maxTotalChargeCurrentSetting`) |
| `{device} Maximum Charging Current` | 0 – 200 | 1 | A | Charging current limit, mains + PV (`maximumChargingCurrentSetting`); 0 = charger off |
| `{device} Maximum Mains Charging Current` | 0 – 200 | 1 | A | Charging current limit from the grid (`maximumMainsChargingCurrentSetting`) |

Charge-current sliders appear only on inverters whose settings include that key. The inverter rejects values above its own rating.

### Select Entities (Dropdowns)

| Entity | Options | Description |
|---|---|---|
| `{device} Output Source Priority` | Utility First (USO) · Solar First (SUB) · Solar+Battery First (SBU). HPVINV08: SUB · SBU · SUF | System power source priority |
| `{device} Charger Source Priority` | Solar + Utility (CSO) · Solar First (SNU) · Solar Only (OSO) | Battery charging source priority |

### Switch Entities

| Entity | Description |
|---|---|
| `{device} Wide AC Input Range (Appliance Mode)` | On = Appliance (wider grid voltage range), off = UPS. Does not stop grid power or grid charging |
| `{device} Grid Export Enable` | Allow/deny exporting excess power to the grid |
| `{device} Backup Mode (SBU Priority)` | Reserve battery capacity for power outages (SBU vs SUB priority) |
| `{device} LCD Backlight` | Inverter screen backlight; only on inverters that list the setting |

### Text Entities

| Entity | Format | Description |
|---|---|---|
| `{device} AC Charging Window` | `HH:MM~HH:MM` | When the battery may charge from the grid; `00:00~00:00` = disabled |
| `{device} Grid Feed-In Window` | `HH:MM~HH:MM` | When battery energy may be fed to the grid; `00:00~00:00` = disabled |

---

## Requirements

| Requirement | Details |
|---|---|
| Home Assistant | **2023.6** or newer |
| Siseli account | Active account at [solar.siseli.com](https://solar.siseli.com) |
| Station ID | Numeric `stationId` from the Siseli portal (usually 18 digits) |
| Network | HA must reach `https://solar.siseli.com` |

---

## Installation

### Marketplace (Home Assistant 2026.11 and newer)

[![Open your Home Assistant instance and show this repository in the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=Conexo-Casa&repository=solar-of-things-ha&category=integration)

Or by hand:

1. Go to **Settings → Marketplace**.
2. Select **Add from link** (top right) and enter `Conexo-Casa/solar-of-things-ha`.
   The first time, Home Assistant asks you to connect GitHub. That is a one-time,
   read-only sign-in on github.com.
3. Open **Solar of Things** and select **Install**. The setup screen opens right away; a first
   install doesn't need a restart.

Updates show up under **Settings → Updates**. After an update, Home Assistant shows a
repair that offers to restart.

### HACS (Home Assistant 2026.10 and older)

1. HACS → **Integrations** → **⋮** → **Custom repositories**.
2. Add `https://github.com/Conexo-Casa/solar-of-things-ha`, category **Integration**.
3. Download **Solar of Things**, then restart Home Assistant.

An existing HACS install moves to the Marketplace by itself when you upgrade to 2026.11.

### Manual

1. Download the latest release ZIP from the [Releases page](https://github.com/Conexo-Casa/solar-of-things-ha/releases/latest).
2. Extract and copy the `solar_of_things` folder to:
   ```
   /config/custom_components/solar_of_things/
   ```
3. **Restart Home Assistant.**

---

## Configuration

### Step 1 — Find Your Credentials

1. Open [https://solar.siseli.com](https://solar.siseli.com) and log in.
2. Note your **User ID** (login account name) and **password**.
3. Press **F12** → **Network** tab → refresh the page.
4. *(Optional — the integration can list your stations for you.)* Click any request to `solar.siseli.com` and find `stationId` in the **Payload** tab.

| Value | Where to find it |
|---|---|
| **User ID** | Your account login name on solar.siseli.com |
| **Password** | Your account password |
| **Station ID** | `stationId` field in any API request payload |

### Step 2 — Add the Integration

1. **Settings → Devices & Services → + Add Integration**.
2. Search **Solar of Things**.
3. Choose **User ID + Password** (recommended) and fill in:

   | Field | Required | Description |
   |---|---|---|
   | **User ID** | ✅ | Your Siseli account login name |
   | **Password** | ✅ | Your Siseli account password |
   | **Station ID** | Optional | Leave blank — after login your stations are listed to pick from (auto-selected if you have one). If typed: numeric `stationId`, **not** your inverter/dongle serial or DTU-ID |
   | **Device ID** | Optional | Leave blank to auto-discover all devices |
   | **Time zone** | Optional | Default: `Asia/Manila` |

4. Click **Submit**. The integration logs in, discovers devices, and creates all entities.

> **IOT Token mode** is also available for advanced users who prefer not to store credentials. Tokens expire and require re-entry when they do.

### Step 3 — Verify

Go to **Settings → Devices & Services → Solar of Things** and confirm your devices appear with sensors, controls, and monthly sensors populated.

> Entities show **Unknown** for the first 5 minutes while the first coordinator poll runs.

---

## Energy Dashboard

Go to **Settings → Dashboards → Energy** and configure:

| Dashboard slot | Entity |
|---|---|
| Solar production | `sensor.{device}_pv_input_power` |
| Grid consumption | `sensor.{device}_grid_import_power` |
| Return to grid | `sensor.{device}_grid_feed_in_power` |
| Battery charge | `sensor.{device}_battery_charging_current` |
| Battery discharge | `sensor.{device}_battery_discharge_current` |
| Daily solar (production) | `sensor.station_{id}_daily_pv_generated` |
| Monthly solar (production) | `sensor.station_{id}_monthly_pv_generated` |
| Monthly grid import | `sensor.station_{id}_monthly_grid_import` |

---

## Automation Examples

### Low battery alert
```yaml
automation:
  - alias: "Solar — Low Battery Alert"
    trigger:
      - platform: numeric_state
        entity_id: sensor.1_inverter_battery_state_of_charge
        below: 20
    action:
      - service: notify.mobile_app
        data:
          title: "⚠️ Solar Battery Low"
          message: >
            Battery is at
            {{ states('sensor.1_inverter_battery_state_of_charge') }}%.
```

### Enable grid charging at night
```yaml
automation:
  - alias: "Solar — Enable Grid Charging at Night"
    trigger:
      - platform: time
        at: "22:00:00"
    action:
      - service: select.select_option
        target:
          entity_id: select.1_inverter_charger_source_priority
        data:
          option: "Solar + Utility (CSO)"
```

### Switch to backup mode before a storm
```yaml
automation:
  - alias: "Solar — Backup Mode Before Storm"
    trigger:
      - platform: state
        entity_id: weather.home
        to: "rainy"
    condition:
      - condition: numeric_state
        entity_id: sensor.1_inverter_battery_state_of_charge
        below: 80
    action:
      - service: switch.turn_on
        target:
          entity_id: switch.1_inverter_backup_mode_sbu_priority
      - service: number.set_value
        target:
          entity_id: number.1_inverter_battery_charge_limit
        data:
          value: 95
```

---

## Dashboard Cards

### Quick status overview
```yaml
type: entities
title: ☀️ Solar System
entities:
  - entity: sensor.1_inverter_pv_input_power
    name: Solar Generation
  - entity: sensor.1_inverter_battery_state_of_charge
    name: Battery Level
  - entity: sensor.1_inverter_load_power
    name: Home Load
  - entity: sensor.1_inverter_grid_import_power
    name: Grid Import
  - entity: sensor.1_inverter_grid_feed_in_power
    name: Grid Export
```

### Control panel
```yaml
type: entities
title: 🎛️ Solar Controls
entities:
  - entity: select.1_inverter_output_source_priority
    name: Output Mode
  - entity: select.1_inverter_charger_source_priority
    name: Charger Priority
  - entity: number.1_inverter_battery_charge_limit
  - entity: number.1_inverter_battery_discharge_limit
  - entity: number.1_inverter_grid_charge_limit
  - type: divider
  - entity: switch.1_inverter_grid_charging_ac_input_range
  - entity: switch.1_inverter_grid_feed_in
  - entity: switch.1_inverter_backup_mode_sbu_priority
```

---

## Troubleshooting

| Symptom | Cause | Fix |
|---|---|---|
| "Cannot Connect" on setup | Wrong credentials or network | Check User ID / password and HA network access to solar.siseli.com |
| No devices discovered | Wrong Station ID | Re-read `stationId` from the portal Network tab. A serial number printed on the inverter or WiFi dongle is **not** the Station ID |
| Entities show "Unavailable" | Token expired or portal unreachable | HA will prompt re-auth automatically; check logs |
| Sensors always "Unknown" | API returns null for that field | Normal for sensors not supported by your inverter model |
| Controls do nothing | Settings endpoint varies by firmware | Check HA logs for HTTP status codes |
| Integration not in search | Files in wrong location | Verify `/config/custom_components/solar_of_things/` exists |

### Enable debug logging
```yaml
logger:
  default: info
  logs:
    custom_components.solar_of_things: debug
```
Restart HA, reproduce the issue, then check **Settings → System → Logs**.

---

## Contributing

Adding support for hardware the maintainer doesn't own is exactly what forking
and contributing is for — see [Support & Scope](#support--scope). The fixes
most likely to get merged are the ones that came with a real capture against
real hardware, not a guess.

1. Fork the repo and create a feature branch.
2. Make changes and ensure Python syntax is valid:
   ```bash
   python3 -m py_compile custom_components/solar_of_things/*.py
   ```
3. Open a Pull Request with a clear description.

Bug reports and feature requests: [GitHub Issues](https://github.com/Conexo-Casa/solar-of-things-ha/issues)

---

## Changelog

See **[CHANGELOG.md](CHANGELOG.md)** for full history.

| Version | Highlights |
|---|---|
| **v2.11.2** | Clearer grid sensor and switch names |
| **v2.11.1** | Stale grid feed-in value no longer shown or added to grid import when feed-in is off |
| **v2.11.0** | HPVINV08 output modes corrected; controls for TTNergy and GRENADE-12KL1; LCD Backlight switch |
| **v2.10.1** | PV power in kW on PowMr ECO / MEGA-ECO now converted to W |
| **v2.10.0** | Charge-current sliders, AC charging / grid feed-in windows, signed token refresh (no false re-auth) |
| **v2.9.3** | Dual-MPPT HPVINV04: PV1/PV2 Input Voltage and per-string power, PV Input = PV1 + PV2 |
| **v2.9.2** | Install from the HA 2026.11 Marketplace; hassfest/HACS validation |
| **v2.9.1** | Manyi extra sensors: solar charging current, input/output voltage and frequency, temperatures |
| **v2.9.0** | Station Daily / Yearly / Lifetime PV, extra energy-flow sensors (generation power, load %, PV voltage) |
| **v2.8.5** | Monthly sensors read the real station summary (no false 0) |
| **v2.8.3–2.8.4** | Honest battery/grid estimates, measured grid import, station picker, JC-5052 1000× fix |
| **v2.8.1** | PV Input = PV1 + PV2 on dual-MPPT; PV1/PV2 power and voltage, Grid Voltage sensors |
| **v2.8.0** | SRNE-family mappings, unit-tag-aware power, HA 2026.10 device-registry fix |
| **v2.7.0** | Control writes fixed on models with different setting keys |
| **v2.6.0** | AC output, grid import/feed-in, battery current from energy-flow |
| **v2.5.0–2.5.1** | Energy-flow fallback for inverters without time-series data; HPVINV02 key aliases |
| **v2.4.0** | HACS structure, brand icon, missing API methods fixed, translation keys, device registry fix |
| **v2.3.3** | Correct settings API endpoints from live portal |
| **v2.3.0** | User ID auth, working IOT-Open signing |
| **v2.2.0** | Auto token refresh, HA re-auth flow |
| **v2.0.0** | Control entities (battery, modes, grid) |
| **v1.0.0** | Initial release — monitoring sensors |

---

## License

MIT — see [LICENSE](LICENSE) for details.

---

<p align="center">
  Built by <a href="https://conexocasa.org">Conexo Casa</a> — accessible technology for everyone<br>
  <a href="https://github.com/Conexo-Casa/solar-of-things-ha/issues">Report a Bug</a> ·
  <a href="https://github.com/Conexo-Casa/solar-of-things-ha/issues">Request a Feature</a> ·
  <a href="https://community.home-assistant.io">HA Community Forum</a>
</p>
