"""Hot water mode of CH1 + hot water systems."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import SalusConfigEntry, SalusCoordinator
from .entity import SalusEntity
from .model import HotWaterMode


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SalusConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Add the mode on hot water systems."""
    coordinator = entry.runtime_data
    if coordinator.data.hot_water is not None:
        async_add_entities([SalusHotWaterModeSelect(coordinator)])


class SalusHotWaterModeSelect(SalusEntity, SelectEntity):
    """Auto (schedule), once, on or off."""

    _attr_translation_key = "hot_water_mode"
    _attr_options = [mode.value for mode in HotWaterMode]

    def __init__(self, coordinator: SalusCoordinator) -> None:
        super().__init__(coordinator, "hot_water_mode")

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.data.hot_water is not None

    @property
    def current_option(self) -> str | None:
        hot_water = self.coordinator.data.hot_water
        return hot_water.mode if hot_water else None

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_hot_water_mode(HotWaterMode(option))
