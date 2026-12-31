"""End-to-end in Home Assistant with a simulated Salus cloud (needs Linux + the HA test harness)."""

from __future__ import annotations

import time
from unittest.mock import patch

import pytest
import voluptuous as vol
from homeassistant import config_entries
from homeassistant.components.climate import HVACMode
from homeassistant.const import CONF_PASSWORD, CONF_USERNAME
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.salus_it500.api import (
    Attribute,
    DeviceInfo,
    SalusAuthError,
    parse_attributes,
)
from custom_components.salus_it500.const import CONF_DEVICE_ID, DOMAIN

from conftest import fixture_text

DEVICE = DeviceInfo(device_id="123456789", name="STA00000000", type_id="1")
CREDENTIALS = {CONF_USERNAME: "user@example.com", CONF_PASSWORD: "secret"}


class FakeCloud:
    """Simulated Salus account: writes are applied and reported immediately."""

    devices = [DEVICE]
    login_error: Exception | None = None
    apply_writes = True
    two_zones = False
    hot_water = False

    def __init__(self, session, username, password) -> None:
        self.attributes = parse_attributes(fixture_text("attributes.xml"))
        if FakeCloud.two_zones:
            stamp = self.attributes["A84"].updated_ms
            for name, value in {"S06": "1", "B84": "1850", "B85": "2000", "B89": "0", "B92": "1"}.items():
                self.attributes[name] = Attribute(value, stamp)
        if FakeCloud.hot_water:
            self.attributes = parse_attributes(fixture_text("hot_water_attributes.xml"))
        self.writes: list[tuple[str, str]] = []
        FakeCloud.last = self

    async def login(self) -> None:
        if FakeCloud.login_error:
            raise FakeCloud.login_error

    def reset_session(self) -> None:
        pass

    async def async_get_devices(self):
        return FakeCloud.devices

    async def async_get_attributes(self, device_id):
        return dict(self.attributes)

    async def async_set_attribute(self, device_id, name, value) -> None:
        self.writes.append((name, str(value)))
        if not FakeCloud.apply_writes:
            return
        now = int(time.time() * 1000)
        if name == "F":
            self.attributes = {n: Attribute(a.value, now) for n, a in self.attributes.items()}
        else:
            self.attributes[name] = Attribute(str(value), now)


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture(autouse=True)
def fake_cloud():
    FakeCloud.devices = [DEVICE]
    FakeCloud.login_error = None
    FakeCloud.apply_writes = True
    FakeCloud.two_zones = False
    FakeCloud.hot_water = False
    with (
        patch("custom_components.salus_it500.SalusClient", FakeCloud),
        patch("custom_components.salus_it500.config_flow.SalusClient", FakeCloud),
        patch("custom_components.salus_it500.coordinator.CONFIRM_POLL_DELAYS", (0, 0)),
    ):
        yield FakeCloud


async def _setup(hass: HomeAssistant) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DEVICE.device_id,
        data={**CREDENTIALS, CONF_DEVICE_ID: DEVICE.device_id},
    )
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_config_flow_single_device(hass: HomeAssistant) -> None:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == DEVICE.device_id
    assert result["result"].unique_id == DEVICE.device_id
    assert result["title"] == "Salus Home"  # description from the attributes


async def test_config_flow_invalid_auth(hass: HomeAssistant, fake_cloud) -> None:
    fake_cloud.login_error = SalusAuthError("nope")
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["type"] is FlowResultType.FORM
    assert result["errors"] == {"base": "invalid_auth"}


async def test_config_flow_picks_device(hass: HomeAssistant, fake_cloud) -> None:
    other = DeviceInfo(device_id="555", name="Other", type_id="1")
    fake_cloud.devices = [DEVICE, other]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(result["flow_id"], CREDENTIALS)
    assert result["step_id"] == "device"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_DEVICE_ID: "555"}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["data"][CONF_DEVICE_ID] == "555"


async def test_setup_creates_entities(hass: HomeAssistant) -> None:
    await _setup(hass)
    climate = hass.states.get("climate.home")
    assert climate is not None
    assert climate.state == HVACMode.OFF
    assert climate.attributes["current_temperature"] == 17.5
    assert climate.attributes["temperature"] == 12.1
    assert hass.states.get("sensor.home_room_temperature").state == "17.5"
    assert hass.states.get("binary_sensor.home_battery").state == "off"
    assert hass.states.get("binary_sensor.home_heating").state == "off"


async def test_set_temperature_wakes_and_confirms(hass: HomeAssistant, fake_cloud) -> None:
    await _setup(hass)
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": "climate.home", "temperature": 21.5}, blocking=True
    )
    assert fake_cloud.last.writes == [("F", "60"), ("A85", "2150")]
    assert hass.states.get("climate.home").attributes["temperature"] == 21.5


async def test_hvac_heat_leaves_off_mode(hass: HomeAssistant, fake_cloud) -> None:
    await _setup(hass)
    await hass.services.async_call(
        "climate", "set_hvac_mode", {"entity_id": "climate.home", "hvac_mode": "heat"}, blocking=True
    )
    # Manual flag is already 1 in the recording, so only the off flag changes.
    assert fake_cloud.last.writes == [("F", "60"), ("A89", "0")]
    assert hass.states.get("climate.home").state == HVACMode.HEAT


async def test_unconfirmed_command_is_retried_then_raises(hass: HomeAssistant, fake_cloud) -> None:
    await _setup(hass)
    fake_cloud.apply_writes = False
    with pytest.raises(HomeAssistantError):
        await hass.services.async_call(
            "climate", "set_temperature", {"entity_id": "climate.home", "temperature": 20}, blocking=True
        )
    assert fake_cloud.last.writes == [("F", "60"), ("A85", "2000")] * 2


async def test_boost_and_cancel(hass: HomeAssistant, fake_cloud) -> None:
    await _setup(hass)
    await hass.services.async_call(
        DOMAIN, "boost", {"entity_id": "climate.home", "hours": 2, "temperature": 21}, blocking=True
    )
    assert fake_cloud.last.writes == [("F", "60"), ("A85", "2100"), ("A91", "2")]
    assert hass.states.get("binary_sensor.home_boost").state == "on"
    assert hass.states.get("climate.home").attributes["boost_hours"] == 2
    fake_cloud.last.writes.clear()
    await hass.services.async_call(DOMAIN, "cancel_boost", {"entity_id": "climate.home"}, blocking=True)
    assert fake_cloud.last.writes == [("F", "60"), ("A91", "0")]
    assert hass.states.get("binary_sensor.home_boost").state == "off"


async def test_boost_hours_are_validated(hass: HomeAssistant) -> None:
    await _setup(hass)
    with pytest.raises(vol.Invalid):
        await hass.services.async_call(
            DOMAIN, "boost", {"entity_id": "climate.home", "hours": 5}, blocking=True
        )


async def test_single_zone_has_no_zone2_entities(hass: HomeAssistant) -> None:
    await _setup(hass)
    assert hass.states.get("climate.home_zone_2") is None
    assert hass.states.get("sensor.home_zone_2_room_temperature") is None


async def test_two_zone_system(hass: HomeAssistant, fake_cloud) -> None:
    fake_cloud.two_zones = True
    await _setup(hass)
    zone2 = hass.states.get("climate.home_zone_2")
    assert zone2 is not None
    assert zone2.state == HVACMode.HEAT
    assert zone2.attributes["current_temperature"] == 18.5
    assert hass.states.get("sensor.home_zone_2_room_temperature").state == "18.5"
    await hass.services.async_call(
        "climate", "set_temperature", {"entity_id": "climate.home_zone_2", "temperature": 19}, blocking=True
    )
    assert fake_cloud.last.writes == [("F", "60"), ("B85", "1900")]
    assert hass.states.get("climate.home").attributes["temperature"] == 12.1
    assert hass.states.get("binary_sensor.home_zone_2_room_sensor").state == "off"
    assert hass.states.get("number.home_zone_2_temperature_offset").state == "0.0"
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": "number.home_zone_2_temperature_offset", "value": 1.0},
        blocking=True,
    )
    assert fake_cloud.last.writes[-2:] == [("F", "60"), ("S18", "8")]
    assert hass.states.get("number.home_zone_2_temperature_offset").state == "1.0"


async def test_zone2_receiver_out_of_range(hass: HomeAssistant, fake_cloud) -> None:
    fake_cloud.two_zones = True
    entry = await _setup(hass)
    cloud = fake_cloud.last
    cloud.attributes["B84"] = Attribute("6000", cloud.attributes["B84"].updated_ms)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get("sensor.home_zone_2_room_temperature").state == "unavailable"
    assert hass.states.get("binary_sensor.home_zone_2_room_sensor").state == "on"
    zone2 = hass.states.get("climate.home_zone_2")
    assert zone2.state == HVACMode.HEAT
    assert zone2.attributes["current_temperature"] is None


async def test_temperature_offset(hass: HomeAssistant, fake_cloud) -> None:
    await _setup(hass)
    assert hass.states.get("number.home_temperature_offset").state == "0.0"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.home_temperature_offset", "value": -1.5}, blocking=True
    )
    assert fake_cloud.last.writes == [("F", "60"), ("S17", "3")]
    assert hass.states.get("number.home_temperature_offset").state == "-1.5"
    assert hass.states.get("number.home_zone_2_temperature_offset") is None


async def test_heating_only_has_no_hot_water_entities(hass: HomeAssistant) -> None:
    await _setup(hass)
    assert hass.states.get("select.home_hot_water_mode") is None
    assert hass.states.get("number.home_hot_water_boost") is None
    assert hass.states.get("binary_sensor.home_hot_water") is None


async def test_hot_water(hass: HomeAssistant, fake_cloud) -> None:
    fake_cloud.hot_water = True
    await _setup(hass)
    writes = fake_cloud.last.writes
    assert hass.states.get("select.home_hot_water_mode").state == "auto"
    # Recorded just as a boost started: the hours arrived before the status changed.
    assert hass.states.get("number.home_hot_water_boost").state == "1"
    assert hass.states.get("binary_sensor.home_hot_water").state == "off"

    await hass.services.async_call(
        "select",
        "select_option",
        {"entity_id": "select.home_hot_water_mode", "option": "once"},
        blocking=True,
    )
    assert writes == [("F", "60"), ("C42", "1")]
    assert hass.states.get("select.home_hot_water_mode").state == "once"

    # Starting a boost is written even when the hours are unchanged.
    for hours in (2, 2, 0):
        writes.clear()
        await hass.services.async_call(
            "number",
            "set_value",
            {"entity_id": "number.home_hot_water_boost", "value": hours},
            blocking=True,
        )
        assert writes == [("F", "60"), ("C43", str(hours))]
        assert hass.states.get("number.home_hot_water_boost").state == str(hours)


async def test_heating_next_change(hass: HomeAssistant, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-07-02 13:02:00+00:00")  # Thursday, 14:02 local
    await _setup(hass)
    # The recording is off: the schedule is shown in every mode.
    assert hass.states.get("climate.home").state == HVACMode.OFF
    state = hass.states.get("sensor.home_heating_next_change")
    assert state.state == "2026-07-02T15:00:00+00:00"
    assert state.attributes["next_temp"] == 21.0
    schedule = state.attributes["schedule"]
    assert list(schedule) == [
        "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
    ]
    assert all(len(changes) == 6 for changes in schedule.values())
    assert schedule["monday"][0] == {"time": "06:00", "temp": 21.0}
    assert hass.states.get("sensor.home_hot_water_next_change") is None


async def test_hot_water_next_change(hass: HomeAssistant, fake_cloud, freezer) -> None:
    await hass.config.async_set_time_zone("Europe/London")
    freezer.move_to("2026-12-31 14:02:00+00:00")
    fake_cloud.hot_water = True
    entry = await _setup(hass)
    state = hass.states.get("sensor.home_hot_water_next_change")
    assert state.state == "2026-12-31T18:00:00+00:00"
    assert state.attributes["next_state"] == "on"
    assert state.attributes["schedule"]["monday"][1] == {"time": "07:40", "state": "off"}
    heating = hass.states.get("sensor.home_heating_next_change")
    assert heating.state == "2026-12-31T16:00:00+00:00"
    assert heating.attributes["next_temp"] == 19.0

    # A day that cannot be decoded hides the whole week.
    fake_cloud.last.attributes["C03"] = Attribute("", 1)
    await entry.runtime_data.async_refresh()
    await hass.async_block_till_done()
    state = hass.states.get("sensor.home_hot_water_next_change")
    assert state.state == "unknown"
    assert state.attributes["next_state"] is None
    assert state.attributes["schedule"] is None


async def test_diagnostics_redacts_credentials(hass: HomeAssistant) -> None:
    from custom_components.salus_it500.diagnostics import async_get_config_entry_diagnostics

    entry = await _setup(hass)
    data = await async_get_config_entry_diagnostics(hass, entry)
    assert data["entry"]["username"] == "**REDACTED**"
    assert data["entry"]["password"] == "**REDACTED**"
    assert data["entry"]["device_id"] == "**REDACTED**"
    assert data["state"]["zones"]["zone1"]["room_temperature"] == 17.5
    assert "A84" in data["attributes"]
    assert "Phone1" not in data["attributes"]
    assert "Rule" not in data["attributes"]


async def test_unload(hass: HomeAssistant) -> None:
    entry = await _setup(hass)
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert entry.state is config_entries.ConfigEntryState.NOT_LOADED
