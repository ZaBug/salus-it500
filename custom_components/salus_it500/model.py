"""Thermostat state decoded from the raw attributes. No Home Assistant imports."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, time, timedelta
from enum import IntEnum, StrEnum
from itertools import batched

from .api import Attribute

# Zone attributes are the zone letter plus a number: A = zone 1 (the thermostat
# itself), B = zone 2 (an iT300TX receiver). Temperatures are in 0.01 °C.
ROOM_TEMP = "84"
SETPOINT = "85"
RELAY = "87"
TEMP_HOLD = "88"  # 0 = follow schedule, 1 = temporary hold
OFF = "89"  # 1 = zone off
FROST_ACTIVE = "90"
BOOST_HOURS = "91"  # hours left; writing N > 0 starts a boost, 0 cancels it
MANUAL = "92"  # 1 = manual mode

# Hot water, only meaningful on CH1 + hot water systems.
HW_MODE = "C42"
HW_BOOST_HOURS = "C43"  # hours left; writing N > 0 starts a boost, 0 cancels it
HW_RELAY = "C45"
HW_REPORT_ATTRS = (HW_MODE, HW_RELAY)

ATTR_BATTERY = "S03"  # "0" = OK (same rule as the website's battery_check.php)
ATTR_SYSTEM_TYPE = "S06"
ATTR_FROST_TEMP = "S09"
ATTR_FIRMWARE = "S13"
ATTR_ONLINE = "online"
ATTR_RSSI = "rfrssi"
ATTR_DESCRIPTION = "desc"
# Temperature offset of each zone, 0.5 °C steps: 0 = -3 °C, 6 = 0, 12 = +3 °C.
ATTR_OFFSET = {"A": "S17", "B": "S18"}
OFFSET_ZERO = 6
OFFSET_STEP = 0.5
MIN_OFFSET = -3.0
MAX_OFFSET = 3.0
# Write-only in practice: "Turn On Refresh Mode for X Seconds (Recommend X=60)".
# The gateway wakes the thermostat, which reports every attribute within seconds.
ATTR_REFRESH = "F"

# Zone attributes the thermostat reports together; their newest timestamp is the last report.
REPORT_SUFFIXES = (ROOM_TEMP, SETPOINT, RELAY, OFF, TEMP_HOLD)

# A broken cloud session once reported 32/32 (salusfy issues #9 and #31): never trust it.
BOGUS_TEMP = 32.0

# Room temperature reported when the thermostat has no reading of a zone: the
# placeholder on single-zone units, and zone 2 while the iT300 link is lost (#6).
NO_READING_TEMP = 60.0

# Boost length accepted by the thermostat (the manual documents 1, 2 or 3 hours).
MIN_BOOST_HOURS = 1
MAX_BOOST_HOURS = 3

# Weekly programs: the channel letter plus 00 (Monday) to 06 (Sunday).
# Every character is a number, offset by the code of "0": "7N" is 07:30.
WEEKDAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
HW_PREFIX = "C"
HEATING_PROGRAM_LENGTH = 24  # 6 changes of hour, minute, degrees, tenths
HW_PROGRAM_LENGTH = 12  # 3 on/off pairs of hour, minute
MIN_PROGRAM_DEGREES = 5
MAX_PROGRAM_DEGREES = 35


class Zone(IntEnum):
    """Heating zone; the value is the zone number shown to users."""

    ONE = 1
    TWO = 2

    @property
    def prefix(self) -> str:
        """Attribute letter of the zone."""
        return "A" if self is Zone.ONE else "B"

    def attr(self, suffix: str) -> str:
        """Attribute name of a zone attribute, e.g. Zone.TWO.attr(SETPOINT) == "B85"."""
        return f"{self.prefix}{suffix}"

    @property
    def offset_attr(self) -> str:
        """Attribute of the zone's temperature offset."""
        return ATTR_OFFSET[self.prefix]


class SystemType(IntEnum):
    """S06: what the thermostat controls."""

    CH1 = 0
    CH1_CH2 = 1
    CH1_HOT_WATER = 2


class Mode(StrEnum):
    """Zone operating mode."""

    OFF = "off"
    MANUAL = "manual"
    AUTO = "auto"
    TEMP_HOLD = "temp_hold"


class HotWaterMode(StrEnum):
    """Hot water operating mode."""

    AUTO = "auto"
    ONCE = "once"
    ON = "on"
    OFF = "off"


# The API label gives the order: "Hot Water Mode(Auto, Once, On or Off)".
HW_MODE_VALUES = {
    HotWaterMode.AUTO: "0",
    HotWaterMode.ONCE: "1",
    HotWaterMode.ON: "2",
    HotWaterMode.OFF: "3",
}


@dataclass(frozen=True, slots=True)
class ScheduleChange:
    """One weekly change; the value is a setpoint in °C, or on/off for the hot water."""

    weekday: int  # 0 = Monday
    hour: int
    minute: int
    value: float | bool


type Schedule = tuple[ScheduleChange, ...]  # Monday to Sunday, in time order


@dataclass(frozen=True, slots=True)
class HotWaterState:
    """Decoded state of the hot water channel."""

    mode: HotWaterMode | None
    running: bool | None
    boost_hours: int | None
    schedule: Schedule | None
    last_report_ms: int


@dataclass(frozen=True, slots=True)
class ZoneState:
    """Decoded state of one heating zone."""

    room_temperature: float | None
    setpoint: float | None
    heating: bool
    mode: Mode
    frost_active: bool
    boost_hours: int
    temperature_offset: float | None
    schedule: Schedule | None
    last_report_ms: int

    @property
    def boost_active(self) -> bool:
        """True while a boost is counting down."""
        return self.boost_hours > 0


@dataclass(frozen=True, slots=True)
class ThermostatState:
    """Decoded zones plus system diagnostics."""

    zones: dict[Zone, ZoneState]
    hot_water: HotWaterState | None
    system_type: SystemType | None
    battery_low: bool | None
    online: bool | None
    rssi: int | None
    firmware: str | None
    frost_temperature: float | None
    description: str | None

    @property
    def zone1(self) -> ZoneState:
        """Zone 1 is always present."""
        return self.zones[Zone.ONE]

    @property
    def last_report_ms(self) -> int:
        """Newest report of any zone or the hot water."""
        reports = [zone.last_report_ms for zone in self.zones.values()]
        if self.hot_water is not None:
            reports.append(self.hot_water.last_report_ms)
        return max(reports)

    @property
    def plausible(self) -> bool:
        """False for the 32/32 pattern of a broken session."""
        zone = self.zone1
        return not (zone.room_temperature == BOGUS_TEMP and zone.setpoint == BOGUS_TEMP)


def _value(attrs: dict[str, Attribute], name: str) -> str | None:
    attr = attrs.get(name)
    if attr is None or attr.value == "":
        return None
    return attr.value


def _centi(attrs: dict[str, Attribute], name: str) -> float | None:
    raw = _value(attrs, name)
    if raw is None or not raw.lstrip("-").isdigit():
        return None
    return int(raw) / 100


def _offset(attrs: dict[str, Attribute], name: str) -> float | None:
    raw = _int(attrs, name)
    if raw is None or not 0 <= raw <= 2 * OFFSET_ZERO:
        return None
    return (raw - OFFSET_ZERO) * OFFSET_STEP


def _room(attrs: dict[str, Attribute], zone: Zone) -> float | None:
    temperature = _centi(attrs, zone.attr(ROOM_TEMP))
    return None if temperature == NO_READING_TEMP else temperature


def _flag(attrs: dict[str, Attribute], name: str) -> bool | None:
    raw = _value(attrs, name)
    return None if raw is None else raw == "1"


def _int(attrs: dict[str, Attribute], name: str) -> int | None:
    raw = _value(attrs, name)
    if raw is None:
        return None
    token = raw.split()[0] if raw.split() else ""
    return int(token) if token.lstrip("-").isdigit() else None


def decode_mode(attrs: dict[str, Attribute], zone: Zone = Zone.ONE) -> Mode:
    """Consolidated mode from the off / manual / temp hold flags."""
    if _flag(attrs, zone.attr(OFF)):
        return Mode.OFF
    if _flag(attrs, zone.attr(MANUAL)):
        return Mode.MANUAL
    if _flag(attrs, zone.attr(TEMP_HOLD)):
        return Mode.TEMP_HOLD
    return Mode.AUTO


def _program(
    attrs: dict[str, Attribute], prefix: str, weekday: int, length: int
) -> list[int] | None:
    raw = _value(attrs, f"{prefix}{weekday:02d}")
    if raw is None or len(raw) != length:
        return None
    return [ord(char) - ord("0") for char in raw]


def _valid_time(hour: int, minute: int) -> bool:
    return 0 <= hour < 24 and 0 <= minute < 60


def _in_time_order(changes: list[ScheduleChange]) -> Schedule:
    return tuple(sorted(changes, key=lambda c: (c.weekday, c.hour, c.minute)))


def decode_heating_schedule(attrs: dict[str, Attribute], zone: Zone) -> Schedule | None:
    """Weekly setpoint changes of a zone.

    None if any part cannot be decoded: a partial week would give a wrong next change.
    """
    changes = []
    for weekday in range(len(WEEKDAYS)):
        program = _program(attrs, zone.prefix, weekday, HEATING_PROGRAM_LENGTH)
        if program is None:
            return None
        for hour, minute, degrees, tenths in batched(program, 4):
            valid_setpoint = (
                MIN_PROGRAM_DEGREES <= degrees <= MAX_PROGRAM_DEGREES and 0 <= tenths <= 9
            )
            if not _valid_time(hour, minute) or not valid_setpoint:
                return None
            changes.append(ScheduleChange(weekday, hour, minute, degrees + tenths / 10))
    return _in_time_order(changes)


def decode_hot_water_schedule(attrs: dict[str, Attribute]) -> Schedule | None:
    """Weekly on/off changes of the hot water, or None if any part cannot be decoded."""
    changes = []
    for weekday in range(len(WEEKDAYS)):
        program = _program(attrs, HW_PREFIX, weekday, HW_PROGRAM_LENGTH)
        if program is None:
            return None
        for index, (hour, minute) in enumerate(batched(program, 2)):
            if not _valid_time(hour, minute):
                return None
            changes.append(ScheduleChange(weekday, hour, minute, index % 2 == 0))
    return _in_time_order(changes)


def next_change(schedule: Schedule, now: datetime) -> tuple[datetime, ScheduleChange] | None:
    """First change after now, which must be in the thermostat's local time."""
    upcoming = []
    for change in schedule:
        date = now.date() + timedelta(days=(change.weekday - now.weekday()) % 7)
        when = datetime.combine(date, time(change.hour, change.minute), now.tzinfo)
        if when <= now:
            when += timedelta(days=7)
        upcoming.append((when, change))
    return min(upcoming, key=lambda item: item[0], default=None)


def decode_zone(attrs: dict[str, Attribute], zone: Zone) -> ZoneState:
    """Decode one zone."""
    return ZoneState(
        room_temperature=_room(attrs, zone),
        setpoint=_centi(attrs, zone.attr(SETPOINT)),
        heating=bool(_flag(attrs, zone.attr(RELAY))),
        mode=decode_mode(attrs, zone),
        frost_active=bool(_flag(attrs, zone.attr(FROST_ACTIVE))),
        boost_hours=_int(attrs, zone.attr(BOOST_HOURS)) or 0,
        temperature_offset=_offset(attrs, zone.offset_attr),
        schedule=decode_heating_schedule(attrs, zone),
        last_report_ms=max(
            (attrs[zone.attr(s)].updated_ms for s in REPORT_SUFFIXES if zone.attr(s) in attrs),
            default=0,
        ),
    )


def decode_hot_water(attrs: dict[str, Attribute]) -> HotWaterState:
    """Decode the hot water channel."""
    raw_mode = _value(attrs, HW_MODE)
    return HotWaterState(
        mode=next((mode for mode, value in HW_MODE_VALUES.items() if value == raw_mode), None),
        running=_flag(attrs, HW_RELAY),
        boost_hours=_int(attrs, HW_BOOST_HOURS),
        schedule=decode_hot_water_schedule(attrs),
        last_report_ms=max(
            (attrs[name].updated_ms for name in HW_REPORT_ATTRS if name in attrs), default=0
        ),
    )


def decode(attrs: dict[str, Attribute]) -> ThermostatState:
    """Decode the attributes of an iT500.

    Zone 2 only exists on CH1+CH2 systems and hot water on CH1 + hot water systems.
    """
    raw_type = _int(attrs, ATTR_SYSTEM_TYPE)
    try:
        system_type = SystemType(raw_type) if raw_type is not None else None
    except ValueError:
        system_type = None
    zones = {Zone.ONE: decode_zone(attrs, Zone.ONE)}
    if system_type is SystemType.CH1_CH2:
        zones[Zone.TWO] = decode_zone(attrs, Zone.TWO)
    battery = _value(attrs, ATTR_BATTERY)
    hot_water = decode_hot_water(attrs) if system_type is SystemType.CH1_HOT_WATER else None
    return ThermostatState(
        zones=zones,
        hot_water=hot_water,
        system_type=system_type,
        battery_low=None if battery is None else battery != "0",
        online=_flag(attrs, ATTR_ONLINE),
        rssi=_int(attrs, ATTR_RSSI),
        firmware=_value(attrs, ATTR_FIRMWARE),
        frost_temperature=_centi(attrs, ATTR_FROST_TEMP),
        description=_value(attrs, ATTR_DESCRIPTION),
    )


def mode_writes(mode: Mode, zone: Zone = Zone.ONE) -> list[tuple[str, str]]:
    """Attribute writes that select a mode, in a safe order (off flag last when leaving off)."""
    off, manual, hold = zone.attr(OFF), zone.attr(MANUAL), zone.attr(TEMP_HOLD)
    if mode is Mode.OFF:
        return [(off, "1")]
    if mode is Mode.MANUAL:
        return [(manual, "1"), (off, "0")]
    if mode is Mode.TEMP_HOLD:
        return [(manual, "0"), (hold, "1"), (off, "0")]
    return [(manual, "0"), (hold, "0"), (off, "0")]


def setpoint_value(temperature: float) -> str:
    """Setpoint in the API unit (0.01 °C), on the thermostat's 0.1 °C grid."""
    return str(round(temperature * 10) * 10)


def boost_writes(zone: Zone, hours: int, temperature: float | None) -> list[tuple[str, str]]:
    """Writes that start a boost: optional setpoint first, then the hours."""
    if not MIN_BOOST_HOURS <= hours <= MAX_BOOST_HOURS:
        raise ValueError(f"Boost hours must be {MIN_BOOST_HOURS}-{MAX_BOOST_HOURS}")
    writes = []
    if temperature is not None:
        writes.append((zone.attr(SETPOINT), setpoint_value(temperature)))
    writes.append((zone.attr(BOOST_HOURS), str(hours)))
    return writes


def offset_value(offset: float) -> str:
    """Temperature offset in the API unit (steps of 0.5 °C, 6 = no offset)."""
    if not MIN_OFFSET <= offset <= MAX_OFFSET:
        raise ValueError(f"Offset must be {MIN_OFFSET:g} to {MAX_OFFSET:g} °C")
    return str(round(offset / OFFSET_STEP) + OFFSET_ZERO)
