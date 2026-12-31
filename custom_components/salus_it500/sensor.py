"""Sensors for the Salus iT500."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.typing import StateType
from homeassistant.util import dt as dt_util

from .coordinator import SalusConfigEntry, SalusCoordinator
from .entity import SalusEntity, zone_key
from .model import (
    WEEKDAYS,
    Schedule,
    ThermostatState,
    Zone,
    ZoneState,
    next_change,
)


def _timestamp(ms: int) -> datetime | None:
    return datetime.fromtimestamp(ms / 1000, tz=UTC) if ms else None


@dataclass(frozen=True, kw_only=True)
class SalusZoneSensorDescription(SensorEntityDescription):
    """Sensor of one zone."""

    value_fn: Callable[[ZoneState], StateType]


@dataclass(frozen=True, kw_only=True)
class SalusSystemSensorDescription(SensorEntityDescription):
    """Sensor of the whole thermostat."""

    value_fn: Callable[[ThermostatState], StateType | datetime]


ZONE_SENSORS: tuple[SalusZoneSensorDescription, ...] = (
    SalusZoneSensorDescription(
        key="room_temperature",
        translation_key="room_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda z: z.room_temperature,
    ),
    SalusZoneSensorDescription(
        key="setpoint",
        translation_key="setpoint",
        device_class=SensorDeviceClass.TEMPERATURE,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        suggested_display_precision=1,
        value_fn=lambda z: z.setpoint,
    ),
    SalusZoneSensorDescription(
        key="boost_hours",
        translation_key="boost_hours",
        device_class=SensorDeviceClass.DURATION,
        native_unit_of_measurement=UnitOfTime.HOURS,
        value_fn=lambda z: z.boost_hours,
    ),
)

SYSTEM_SENSORS: tuple[SalusSystemSensorDescription, ...] = (
    SalusSystemSensorDescription(
        key="last_report",
        translation_key="last_report",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda s: _timestamp(s.last_report_ms),
    ),
    SalusSystemSensorDescription(
        key="signal_strength",
        translation_key="signal_strength",
        device_class=SensorDeviceClass.SIGNAL_STRENGTH,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
        entity_category=EntityCategory.DIAGNOSTIC,
        entity_registry_enabled_default=False,
        value_fn=lambda s: s.rssi,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SalusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add sensors."""
    coordinator = entry.runtime_data
    entities: list[SensorEntity] = [
        SalusZoneSensor(coordinator, zone, description)
        for zone in coordinator.data.zones
        for description in ZONE_SENSORS
    ]
    entities += [SalusSystemSensor(coordinator, description) for description in SYSTEM_SENSORS]
    entities += [SalusHeatingNextChange(coordinator, zone) for zone in coordinator.data.zones]
    if coordinator.data.hot_water is not None:
        entities.append(SalusHotWaterNextChange(coordinator))
    async_add_entities(entities)


class SalusZoneSensor(SalusEntity, SensorEntity):
    """Value of one zone."""

    entity_description: SalusZoneSensorDescription

    def __init__(
        self, coordinator: SalusCoordinator, zone: Zone, description: SalusZoneSensorDescription
    ) -> None:
        super().__init__(coordinator, zone_key(zone, description.key))
        self.zone = zone
        self.entity_description = description
        if zone is Zone.TWO:
            self._attr_translation_key = f"zone2_{description.translation_key}"

    @property
    def available(self) -> bool:
        # No value (e.g. zone 2 receiver out of range) shows as unavailable, not unknown.
        return (
            super().available
            and self.zone in self.coordinator.data.zones
            and self.native_value is not None
        )

    @property
    def native_value(self) -> StateType:
        return self.entity_description.value_fn(self.coordinator.data.zones[self.zone])


class SalusSystemSensor(SalusEntity, SensorEntity):
    """Value of the whole thermostat."""

    entity_description: SalusSystemSensorDescription

    def __init__(self, coordinator: SalusCoordinator, description: SalusSystemSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> StateType | datetime:
        return self.entity_description.value_fn(self.coordinator.data)


class SalusNextChange(SalusEntity, SensorEntity):
    """Time of the next schedule change, with the stored week as an attribute.

    Shown in every mode, even while the schedule is not in control.
    """

    _attr_device_class = SensorDeviceClass.TIMESTAMP
    _unrecorded_attributes = frozenset({"schedule"})
    _value_name: str

    @property
    def _schedule(self) -> Schedule | None:
        raise NotImplementedError

    def _format(self, value: float | bool) -> float | str:
        return value

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self._update()

    @callback
    def _handle_coordinator_update(self) -> None:
        self._update()
        super()._handle_coordinator_update()

    def _update(self) -> None:
        """Set the state and attributes together, so they describe the same change."""
        when = value = week = None
        schedule = self._schedule
        if schedule is not None:
            week = {day: [] for day in WEEKDAYS}
            for change in schedule:
                week[WEEKDAYS[change.weekday]].append(
                    {
                        "time": f"{change.hour:02d}:{change.minute:02d}",
                        self._value_name: self._format(change.value),
                    }
                )
            upcoming = next_change(schedule, dt_util.now())
            if upcoming is not None:
                when, change = upcoming
                value = self._format(change.value)
        self._attr_native_value = when
        self._attr_extra_state_attributes = {f"next_{self._value_name}": value, "schedule": week}


class SalusHeatingNextChange(SalusNextChange):
    """Next scheduled setpoint of a zone."""

    _value_name = "temp"

    def __init__(self, coordinator: SalusCoordinator, zone: Zone) -> None:
        key = zone_key(zone, "heating_next_change")
        super().__init__(coordinator, key)
        self._attr_translation_key = key
        self.zone = zone

    @property
    def available(self) -> bool:
        return super().available and self.zone in self.coordinator.data.zones

    @property
    def _schedule(self) -> Schedule | None:
        zone = self.coordinator.data.zones.get(self.zone)
        return zone.schedule if zone else None


class SalusHotWaterNextChange(SalusNextChange):
    """Next time the schedule turns the hot water on or off."""

    _attr_translation_key = "hot_water_next_change"
    _value_name = "state"

    def __init__(self, coordinator: SalusCoordinator) -> None:
        super().__init__(coordinator, "hot_water_next_change")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.hot_water is not None

    @property
    def _schedule(self) -> Schedule | None:
        hot_water = self.coordinator.data.hot_water
        return hot_water.schedule if hot_water else None

    def _format(self, value: float | bool) -> str:
        return "on" if value else "off"
