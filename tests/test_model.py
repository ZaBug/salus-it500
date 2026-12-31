"""Decoding of recorded iT500 attributes."""

from __future__ import annotations

import pytest

from conftest import api, fixture_text, model

Attribute = api.Attribute
Mode = model.Mode


def test_decode_recorded_device():
    state = model.decode(api.parse_attributes(fixture_text("attributes.xml")))
    zone = state.zone1
    assert zone.room_temperature == 17.5
    assert zone.setpoint == 12.1
    assert zone.heating is False
    assert zone.mode is Mode.OFF  # A89=1 even though A92 (manual) is also 1
    assert zone.boost_active is False
    assert state.system_type is model.SystemType.CH1
    assert list(state.zones) == [model.Zone.ONE]  # CH2 placeholders (60.0 C) are ignored
    assert state.battery_low is False
    assert state.online is True
    assert state.rssi == -56
    assert state.firmware == "11.7"
    assert state.frost_temperature == 5.0
    assert state.description == "Home"
    assert zone.temperature_offset == 0.0  # S17=6
    assert state.last_report_ms > 1_700_000_000_000
    assert state.plausible


def _attrs(**values: str) -> dict[str, api.Attribute]:
    return {name: Attribute(value, 1000) for name, value in values.items()}


def test_modes():
    assert model.decode_mode(_attrs(A89="1", A92="0", A88="0")) is Mode.OFF
    assert model.decode_mode(_attrs(A89="0", A92="1", A88="0")) is Mode.MANUAL
    assert model.decode_mode(_attrs(A89="0", A92="0", A88="1")) is Mode.TEMP_HOLD
    assert model.decode_mode(_attrs(A89="0", A92="0", A88="0")) is Mode.AUTO
    assert model.decode_mode(_attrs(B89="1"), model.Zone.TWO) is Mode.OFF


def test_battery_low_when_not_zero():
    assert model.decode(_attrs(S03="1")).battery_low is True
    assert model.decode(_attrs()).battery_low is None


def test_bogus_32_reading_is_not_plausible():
    assert not model.decode(_attrs(A84="3200", A85="3200")).plausible
    assert model.decode(_attrs(A84="3200", A85="2100")).plausible


def test_zone2_only_on_two_zone_systems():
    attrs = _attrs(S06="1", A84="2000", B84="1850", B85="2100", B87="1", B89="0", B92="1", B91="2")
    zone2 = model.decode(attrs).zones[model.Zone.TWO]
    assert zone2.room_temperature == 18.5
    assert zone2.setpoint == 21.0
    assert zone2.heating is True
    assert zone2.mode is Mode.MANUAL
    assert zone2.boost_active is True
    assert model.Zone.TWO.attr(model.SETPOINT) == "B85"


def test_last_report_uses_zone_attributes_only():
    attrs = {
        "A84": Attribute("1750", 5000),
        "S03": Attribute("0", 9000),
        "A85": Attribute("1210", 7000),
    }
    assert model.decode(attrs).zone1.last_report_ms == 7000


def test_setpoint_value_rounds_to_tenths():
    assert model.setpoint_value(21.0) == "2100"
    assert model.setpoint_value(12.1) == "1210"
    assert model.setpoint_value(20.04) == "2000"


def test_mode_writes_leave_off_last():
    assert model.mode_writes(Mode.OFF) == [("A89", "1")]
    assert model.mode_writes(Mode.MANUAL)[-1] == ("A89", "0")
    assert model.mode_writes(Mode.AUTO) == [("A92", "0"), ("A88", "0"), ("A89", "0")]
    assert model.mode_writes(Mode.OFF, model.Zone.TWO) == [("B89", "1")]


def test_boost_writes():
    assert model.boost_writes(model.Zone.ONE, 2, None) == [("A91", "2")]
    assert model.boost_writes(model.Zone.TWO, 3, 21.5) == [("B85", "2150"), ("B91", "3")]
    for hours in (0, 4):
        with pytest.raises(ValueError):
            model.boost_writes(model.Zone.ONE, hours, None)


def test_zone2_without_reading_has_no_room_temperature():
    # The iT500 reports 60.00 C for zone 2 while the iT300 link is lost (#6).
    zone2 = model.decode(_attrs(S06="1", A84="2000", B84="6000", B85="2100")).zones[model.Zone.TWO]
    assert zone2.room_temperature is None
    assert zone2.setpoint == 21.0


def test_temperature_offset():
    state = model.decode(_attrs(S06="1", S17="0", S18="9"))
    assert state.zone1.temperature_offset == -3.0
    assert state.zones[model.Zone.TWO].temperature_offset == 1.5
    assert model.decode(_attrs(S17="13")).zone1.temperature_offset is None
    assert model.decode(_attrs()).zone1.temperature_offset is None
    assert model.Zone.TWO.offset_attr == "S18"


def test_offset_value():
    assert model.offset_value(0) == "6"
    assert model.offset_value(-3) == "0"
    assert model.offset_value(3) == "12"
    assert model.offset_value(0.5) == "7"
    for offset in (-3.5, 3.5):
        with pytest.raises(ValueError):
            model.offset_value(offset)


def test_hot_water_only_on_hot_water_systems():
    values = {"C42": "1", "C43": "2", "C45": "1"}
    assert model.decode(_attrs(S06="0", **values)).hot_water is None
    assert model.decode(_attrs(S06="1", **values)).hot_water is None
    state = model.decode(_attrs(S06="2", **values))
    assert list(state.zones) == [model.Zone.ONE]
    assert state.hot_water.mode is model.HotWaterMode.ONCE
    assert state.hot_water.running is True
    assert state.hot_water.boost_hours == 2


def test_recorded_hot_water_device():
    state = model.decode(api.parse_attributes(fixture_text("hot_water_attributes.xml")))
    assert state.system_type is model.SystemType.CH1_HOT_WATER
    assert list(state.zones) == [model.Zone.ONE]
    assert state.zone1.temperature_offset == -1.0
    assert state.hot_water.mode is model.HotWaterMode.AUTO
    # Recorded just as a boost started: the hours arrived before the status changed.
    assert state.hot_water.boost_hours == 1
    assert state.hot_water.running is False


def test_unknown_hot_water_mode():
    assert model.decode(_attrs(S06="2", C42="7")).hot_water.mode is None


def test_hot_water_report_counts_as_fresh():
    attrs = _attrs(S06="2", A84="2000")
    attrs["C45"] = Attribute("1", 5000)
    # Boost hours are what a command writes, so they do not prove a report.
    attrs["C43"] = Attribute("1", 9000)
    assert model.decode(attrs).last_report_ms == 5000
