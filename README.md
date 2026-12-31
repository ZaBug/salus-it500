# Salus iT500

[![hacs_badge](https://img.shields.io/badge/HACS-Default-41BDF5.svg)](https://github.com/hacs/integration)
[![HA Version](https://img.shields.io/badge/Home%20Assistant-2025.8%2B-blue.svg)](https://www.home-assistant.io/)

Home Assistant integration for the **Salus iT500** internet thermostat, through
the same cloud API the Salus iT500 mobile app uses. Setup from the UI, commands
confirmed by the thermostat, and diagnostics that show how fresh the data is.

> **Status: alpha.** Tested on:
> - Single heating zone. Thermostat firmware `11.7`, gateway `1.5.2.0`.
> - Single heating zone with hot water iT500. Thermostat firmware `11.7`, gateway `1.0.3.2`.
> - Owners have confirmed two-zone systems (iT500 + iT300).\
> Please report what works on yours.

## Why another iT500 integration

The existing `salusfy` components scrape `salus-it500.com`. That site shows the
same data as the app, so the data is not the problem; what was missing:

* **Freshness.** The battery thermostat reports to the gateway only when a value
  changes. On a quiet night the cloud copy can be hours old, and nothing told
  you. This integration exposes the time of the last report.
* **Commands that may never arrive.** The thermostat sleeps; the website
  endpoint accepts a command without saying whether it was applied. Here every
  command first puts the thermostat in *refresh mode* (attribute `F`, which the
  API itself describes as "Turn On Refresh Mode for X Seconds"), then waits for
  a fresh report that contains the new value, and retries once. Measured on the
  test unit: the thermostat reported within **3 seconds** of the refresh request.
* **Errors.** `retCode` of every write is checked, expired tokens are renewed,
  transient errors are retried, and a broken session (the 32 °C / 32 °C reading
  reported in salusfy issues) is discarded instead of shown.

## Entities

| Entity | What it shows |
|---|---|
| `climate.*` | Zone 1 (and `climate.*_zone_2` on two-zone systems). Modes: **Off**, **Heat** (manual setpoint), **Auto** (schedule). Preset **Temporary hold** = schedule paused at a setpoint. Target in 0.1 °C steps |
| `sensor.*_room_temperature`, `_setpoint` | Temperatures as last reported |
| `sensor.*_last_report` | When the thermostat last reported (diagnostic) |
| `sensor.*_boost_remaining`, `binary_sensor.*_boost` | Hours of boost left / boost running |
| `sensor.*_signal_strength` | RF signal between thermostat and gateway (disabled by default) |
| `binary_sensor.*_heating` | Boiler relay on |
| `binary_sensor.*_battery` | Thermostat batteries low |
| `binary_sensor.*_gateway_online` | Gateway connected to the Salus cloud |
| `binary_sensor.*_frost_protection` | Frost protection active |
| `number.*_temperature_offset` | Room temperature calibration, -3 to +3 °C in 0.5 °C steps (config) |
| `select.*_hot_water_mode` | Hot water mode: **Auto** (schedule), **Once**, **On**, **Off** (hot water systems only) |
| `number.*_hot_water_boost` | Hours of hot water boost left; set 1-3 to start, 0 to cancel (hot water systems only) |
| `binary_sensor.*_hot_water` | Hot water on (hot water systems only) |
| `sensor.*_heating_next_change` | Time of the next scheduled setpoint, with the setpoint and the whole week as attributes |
| `sensor.*_hot_water_next_change` | Time the schedule next turns the hot water on or off (hot water systems only) |
| `button.*_refresh` | Wake the thermostat so it reports now |

### Zone 2

On systems with a second heating zone (an iT300TX receiver; the thermostat
reports system type `CH1+CH2`), the integration adds `climate.*_zone_2` and zone 2
room temperature, setpoint, boost, heating and frost protection entities. On
single-zone systems nothing is created. Confirmed by owners of two-zone systems
(iT500 + iT300): both zones are discovered, and room temperature and setpoint
update for each ([#1](https://github.com/ZaBug/salus-it500/issues/1),
[#2](https://github.com/ZaBug/salus-it500/issues/2)).

When the iT500 loses the radio link to the iT300, it reports a zone 2 room
temperature of 60 °C (the same placeholder single-zone units carry). The
integration does not show that value: `sensor.*_zone_2_room_temperature` becomes
unavailable, the zone 2 climate entity has no current temperature, and
`binary_sensor.*_zone_2_room_sensor` (problem, diagnostic) turns on, which
automations can use as a trigger for a fallback
([#6](https://github.com/ZaBug/salus-it500/issues/6)).

### Hot water

When the thermostat reports system type `CH1 + hot water`, the integration adds
the hot water mode, boost and on/off status. Other systems do not get these
entities, even though their thermostats report the same attributes.

### Schedules

The next change sensors read the weekly schedule stored on the thermostat. The
state is the time of the next change. The attributes hold what it changes to
(`next_temp` for heating, `next_state` for hot water) and `schedule`, the full week:

```yaml
next_temp: 19.0
schedule:
  monday:
    - time: "06:00"
      temp: 19.0
    - time: "08:00"
      temp: 14.0
  tuesday:
    # and so on, always Monday to Sunday
```

Hot water entries have `state: "on"` or `"off"` instead of a temperature.
Temperatures are always in °C, whatever unit Home Assistant uses.

Templates can look up a day by name:

```jinja
{{ state_attr('sensor.home_heating_next_change', 'schedule')[now().strftime('%A') | lower] }}
```

A Markdown card can show the week starting from today:

```jinja
{% set week = state_attr('sensor.home_heating_next_change', 'schedule') %}
{% set days = week | list %}
{% set today = now().weekday() %}
{% for day in days[today:] + days[:today] %}
**{{ day | title }}:** {% for c in week[day] %}{{ c.time }} {{ c.temp }}° {% endfor %}

{% endfor %}
```

The sensors show the schedule in every mode, so in **Off**, **Heat** or holiday
mode the change is listed but does not take effect. `schedule` is not recorded in history.
Times use Home Assistant's time zone, which should match the thermostat's.

## Temperature offset

`number.*_temperature_offset` (and `_zone_2_temperature_offset` on two-zone
systems) is the calibration the app offers: the thermostat adds it to the
measured room temperature, -3 to +3 °C in 0.5 °C steps. Attributes `S17` / `S18`
("Display offset (-3C ~ 3C)", 0 = -3 °C, 6 = 0, 12 = +3 °C). Confirmed by an
owner: writing it from Home Assistant works, and the app shows the new value
([#7](https://github.com/ZaBug/salus-it500/issues/7)).

The reported room temperature already includes the offset. To keep it in sync
with another sensor, remove the current offset first:
`new offset = external - (room temperature - current offset)`, rounded to 0.5 °C.
Every change wakes the thermostat, like any command, and costs battery, so write
only when the rounded value differs from the current one.

## Boost

`salus_it500.boost` heats a zone for 1-3 hours, optionally at a new setpoint;
the thermostat counts the hours down and returns to its previous program by
itself. `salus_it500.cancel_boost` stops it. Both target a climate entity and
are confirmed by the thermostat like every other command.

```yaml
action: salus_it500.boost
target:
  entity_id: climate.salus_thermostat
data:
  hours: 2
  temperature: 21
```

The iT500 manual documents boost (1, 2 or 3 hours) for hot water; the heating
boost uses the zone attribute `A91` (`B91` for zone 2), which the API describes
as "CH1 Boost Remaining hours".

## Installation

1. Install the integration and restart Home Assistant:
   * **Home Assistant 2026.11+ (Marketplace):** Settings → **Marketplace** →
     search **Salus iT500** → **Install**, then restart when prompted.
   * **Older Home Assistant (HACS):** HACS → search **Salus iT500** →
     **Download**, then restart Home Assistant.
     Or open it directly:
     [![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ZaBug&repository=salus-it500&category=integration)
2. Settings → Devices & services → **Add integration** → **Salus iT500**.
3. Enter the email and password of the Salus iT500 app. If the account has more
   than one thermostat, pick one (add the integration again for the others).

**Password with special characters?** Salus silently drops them when the
password is created, while the app and the website accept both forms. If the
login fails, try the password without the special characters.

## Options

| Option | Default | Notes |
|---|---|---|
| Cloud polling interval | 60 s | 30–600 s. Reads the cloud copy; does not wake the thermostat, costs no battery |
| Wake the thermostat every | 0 (never) | 0–1440 min. Forces a full report on a schedule. Uses thermostat battery; commands always wake it anyway |

## How it works

* Login: `POST https://sal-emea-p01-api.arrayent.com/acc/applications/SalusService/sessions`
  with the MD5 hash of the password; the answer is a user id and a security token.
* Reading: `getDeviceAttributesWithValues` returns every attribute with the time
  the device last reported it (`updTime`).
* Writing: `setMultiDeviceAttributes2`, one attribute per call (the device reports
  `multiAttributeCapable=false`).

| Attribute | Meaning |
|---|---|
| `A84` / `A85` | Room temperature / setpoint (0.01 °C) |
| `A87` | Relay (heating) |
| `A88` / `A89` / `A92` | Temporary hold / off / manual flags |
| `A90`, `A91` | Frost protection active, boost hours left (write 1-3 to start, 0 to cancel) |
| `B84`-`B94` | Zone 2, same layout as zone 1 |
| `C42` | Hot water mode: 0 = auto, 1 = once, 2 = on, 3 = off |
| `C43` / `C45` | Hot water boost hours left (write 1-3 to start, 0 to cancel) / on/off status |
| `A00`-`A06`, `B00`-`B06`, `C00`-`C06` | Weekly schedule of zone 1, zone 2 and hot water, Monday to Sunday |
| `S17` / `S18` | Temperature offset zone 1 / zone 2 (0.5 °C steps, 6 = 0) |
| `S06` | System type: 0 = CH1, 1 = CH1+CH2, 2 = CH1 + hot water |
| `S03` | Battery: `0` = OK |
| `online`, `rfrssi` | Gateway online, RF signal |
| `F` | Refresh mode for N seconds |

## Known limitations

* The schedules are read-only: change them in the Salus app or on the thermostat.
* Advance, skip and delay are not implemented: the thermostat has no such
  commands, so they would be Home Assistant timers; an automation does the same.
* The API host is the EMEA endpoint used by the app; other regions are untested.

## Credits

* [RichyA/pyit500](https://github.com/RichyA/pyit500) (MIT): the Arrayent API
  and attribute map this client is based on.
* [floringhimie/salusfy](https://github.com/floringhimie/salusfy),
  [matthewturner/salusfy](https://github.com/matthewturner/salusfy) and
  [gonzague/salusfy](https://github.com/gonzague/salusfy): the original Home
  Assistant integrations and the issues reported by their users (broken-session
  readings, battery check, 0.1 °C steps, mode switching).

The client was written for this project; no code was copied from the projects
without a license. This project is not affiliated with Salus Controls.

## License

[MIT](LICENSE)
