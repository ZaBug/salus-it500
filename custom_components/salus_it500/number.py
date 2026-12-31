"""Temperature offset (calibration) of each zone and hot water boost."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature, UnitOfTime
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SalusConfigEntry, SalusCoordinator
from .entity import SalusEntity, zone_key
from .model import MAX_BOOST_HOURS, MAX_OFFSET, MIN_OFFSET, OFFSET_STEP, Zone


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SalusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add one offset per zone, and the boost on hot water systems."""
    coordinator = entry.runtime_data
    entities: list[NumberEntity] = [
        SalusOffsetNumber(coordinator, zone) for zone in coordinator.data.zones
    ]
    if coordinator.data.hot_water is not None:
        entities.append(SalusHotWaterBoostNumber(coordinator))
    async_add_entities(entities)


class SalusOffsetNumber(SalusEntity, NumberEntity):
    """Offset added by the thermostat to the measured room temperature."""

    # No temperature device class: an offset must not be converted like an absolute temperature.
    _attr_entity_category = EntityCategory.CONFIG
    _attr_mode = NumberMode.BOX
    _attr_native_min_value = MIN_OFFSET
    _attr_native_max_value = MAX_OFFSET
    _attr_native_step = OFFSET_STEP
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS

    def __init__(self, coordinator: SalusCoordinator, zone: Zone) -> None:
        super().__init__(coordinator, zone_key(zone, "temperature_offset"))
        self.zone = zone
        self._attr_translation_key = zone_key(zone, "temperature_offset")

    @property
    def available(self) -> bool:
        return (
            super().available
            and self.zone in self.coordinator.data.zones
            and self.native_value is not None
        )

    @property
    def native_value(self) -> float | None:
        return self.coordinator.data.zones[self.zone].temperature_offset

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_temperature_offset(value, self.zone)


class SalusHotWaterBoostNumber(SalusEntity, NumberEntity):
    """Hot water boost hours left; set 1-3 to start a boost, 0 to cancel it."""

    _attr_translation_key = "hot_water_boost"
    _attr_device_class = NumberDeviceClass.DURATION
    _attr_native_min_value = 0
    _attr_native_max_value = MAX_BOOST_HOURS
    _attr_native_step = 1
    _attr_native_unit_of_measurement = UnitOfTime.HOURS

    def __init__(self, coordinator: SalusCoordinator) -> None:
        super().__init__(coordinator, "hot_water_boost")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.hot_water is not None

    @property
    def native_value(self) -> int | None:
        hot_water = self.coordinator.data.hot_water
        return hot_water.boost_hours if hot_water else None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_hot_water_boost(round(value))
