"""Tests for catalogue-driven entity discovery.

The catalogue payload is the portal's own model of a device, so these tests
work on captured fragments rather than on a live API: parsing and
classification are pure functions and must stay that way.

Three behaviours matter most and are pinned here:

* a setting never becomes a control unless its range is known
  (``CATALOGUE_LIMITS``) — the API publishes no min/max, and an unvalidated
  range is how an automation rewrites a 240 V limit to 120 V;
* entities the portal hides by default (BMS group, per-cell voltages) are
  created disabled, never skipped, so enabling them later needs no release;
* keys that already have an entity in the field keep their established name,
  otherwise the migration would rename entities and lose their history.
"""
from __future__ import annotations

from typing import Any

import pytest

from custom_components.solar_of_things.catalogue import (
    PLATFORM_NUMBER,
    PLATFORM_SELECT,
    PLATFORM_SENSOR,
    PLATFORM_SWITCH,
    PLATFORM_TEXT,
    Attribute,
    build_specs,
    classify,
    parse_catalogue,
    derived_specs,
    station_specs,
)
from custom_components.solar_of_things.const import (
    CATALOGUE_LIMITS,
)


def _attr(**overrides: Any) -> Attribute:
    base: dict[str, Any] = dict(
        key="sample",
        name="Sample",
        unit="",
        group="More",
        order=0,
        value_type=1,
        enum_values=(),
        is_state=False,
        is_config=False,
        is_writable=False,
        is_readable=False,
    )
    base.update(overrides)
    return Attribute(**base)


def _group(name: str, *attributes: dict) -> dict:
    return {"name": name, "attributes": list(attributes)}


def test_parse_catalogue_reads_envelope_and_attributes():
    payload = {
        "code": 0,
        "data": {
            "gatherProtocolVersionId": "MH2081759",
            "attributesGroups": [
                _group(
                    "Battery Status",
                    {
                        "key": "batteryVoltage",
                        "nameDisplay": "Battery Voltage",
                        "unit": "V",
                        "orderNumber": 980,
                        "isStateAttribute": True,
                    },
                    {
                        "key": "batteryCapacity",
                        "unit": "%",
                        "isStateAttribute": True,
                    },
                )
            ],
        },
    }

    catalogue = parse_catalogue(payload)

    assert catalogue.protocol == "MH2081759"
    assert [a.key for a in catalogue.attributes] == ["batteryVoltage", "batteryCapacity"]
    first = catalogue.attributes[0]
    assert first.name == "Battery Voltage"
    assert first.group == "Battery Status"
    assert first.is_state is True
    assert first.is_config is False
    # No nameDisplay on the second attribute: the key is the fallback.
    assert catalogue.attributes[1].name == "batteryCapacity"


def test_parse_catalogue_tolerates_garbage():
    assert parse_catalogue(None).attributes == ()
    assert parse_catalogue({}).attributes == ()
    assert parse_catalogue({"data": {"attributesGroups": "nope"}}).attributes == ()


def test_state_attribute_with_unit_becomes_sensor():
    spec = classify(_attr(key="batteryVoltage", name="Battery Voltage", unit="V", is_state=True))

    assert spec is not None
    assert spec.platform == PLATFORM_SENSOR
    assert spec.unit == "V"
    assert spec.device_class == "voltage"
    assert spec.enabled_default is True
    assert spec.read_only is True


@pytest.mark.parametrize("unit,expected_unit", [("kW", "kW"), ("kVA", "kVA"), ("mV", "mV")])
def test_units_unknown_to_the_old_mapper_keep_their_unit(unit, expected_unit):
    spec = classify(_attr(key="gridConnectedPowers", name="Grid connected power", unit=unit, is_state=True))

    assert spec is not None
    assert spec.unit == expected_unit


def test_bms_group_and_cell_voltages_are_created_disabled():
    bms = classify(_attr(key="bmsChargingCurrent", unit="A", group="BMS Status", is_state=True))
    cell = classify(_attr(key="tqfBatteryVoltage7", unit="mV", is_state=True))

    assert bms is not None and bms.enabled_default is False
    assert cell is not None and cell.enabled_default is False


def test_writable_setting_with_known_limits_becomes_number():
    key = next(iter(CATALOGUE_LIMITS))
    low, high, step = CATALOGUE_LIMITS[key]

    spec = classify(
        _attr(
            key=key,
            name="Maximum Charging Current Setting",
            unit="A",
            is_config=True,
            is_writable=True,
            is_readable=True,
        )
    )

    assert spec is not None
    assert spec.platform == PLATFORM_NUMBER
    assert spec.limits == (low, high, step)
    assert spec.read_only is False


def test_writable_setting_without_limits_is_never_a_control():
    spec = classify(
        _attr(
            key="batteryOvervoltageShutdownVoltage",
            name="Battery Overvoltage Shutdown Voltage",
            unit="V",
            is_config=True,
            is_writable=True,
            is_readable=True,
        )
    )

    assert spec is not None
    assert spec.platform == PLATFORM_SENSOR
    assert spec.read_only is True
    assert spec.enabled_default is False


def test_enum_setting_maps_to_switch_or_select():
    two = classify(
        _attr(
            key="batteryEqualizationModeEnableSetting",
            is_config=True,
            is_writable=True,
            enum_values=(("0", "Off"), ("1", "On")),
        )
    )
    three = classify(
        _attr(
            key="outputSourcePrioritySetting",
            is_config=True,
            is_writable=True,
            enum_values=(("0", "Utility First"), ("1", "Solar First"), ("2", "SBU")),
        )
    )

    assert two is not None and two.platform == PLATFORM_SWITCH
    assert three is not None and three.platform == PLATFORM_SELECT
    assert three.options == ("Utility First", "Solar First", "SBU")


def test_window_setting_maps_to_text():
    spec = classify(
        _attr(key="acChargingTime", is_config=True, is_writable=True, unit="")
    )

    assert spec is not None
    assert spec.platform == PLATFORM_TEXT


def test_destructive_commands_are_never_published():
    for key in ("clearFaultInformation", "clearPowerGeneration", "controlParametersToDefaultValue"):
        assert classify(_attr(key=key, is_config=True, is_writable=True)) is None


def test_entities_use_the_vendor_label():
    """Names follow the portal so the entity list can be compared with the app."""
    spec = classify(
        _attr(key="acInputVoltage", name="AC input voltage", unit="V", is_state=True)
    )

    assert spec is not None
    assert spec.name == "AC input voltage"


def test_derived_and_station_specs_are_split():
    """Two tables, two jobs: calculated readings vs station summaries."""
    derived = derived_specs()
    station = station_specs()

    assert "batterySOC" in derived
    assert "pvInputPower" in derived
    assert all(spec.platform == "sensor" for spec in derived.values())
    assert not any(key.startswith("monthly_") for key in derived)

    assert "monthly_pv_generated" in station
    assert "lifetime_pv_generated" in station
    assert not any(key in station for key in derived)


def test_voltage_limits_scale_with_the_battery_family():
    from custom_components.solar_of_things.catalogue import detect_voltage_family, limits_for

    key = "batteryConstantChargingVoltageSetting"
    limits_24 = limits_for(key, 24)
    limits_48 = limits_for(key, 48)

    assert limits_24 == (26.0, 30.0, 0.1)
    assert limits_48 == (52.0, 60.0, 0.1)
    # Without a known family there is no range, so no control.
    assert limits_for(key, None) is None


def test_voltage_family_detection():
    from custom_components.solar_of_things.catalogue import detect_voltage_family

    assert detect_voltage_family({"batteryConstantChargingVoltageSetting": {"value": 29.1}}) == 24
    assert detect_voltage_family({"batteryConstantChargingVoltageSetting": {"value": 58.4}}) == 48
    assert detect_voltage_family({"batteryConstantChargingVoltageSetting": {"value": 0}}) is None
    assert detect_voltage_family({}) is None


def test_ac_voltage_settings_never_become_controls():
    """Mains/output AC voltage must not scale with the battery pack."""
    spec = classify(
        _attr(
            key="lowPointOfMainsPowerLossVoltage",
            unit="V",
            is_config=True,
            is_writable=True,
        ),
        voltage_family=24,
    )

    assert spec is not None
    assert spec.platform == PLATFORM_SENSOR
    assert spec.enabled_default is False


def test_capability_probe_drops_attributes_the_model_does_not_report():
    """The catalogue is the protocol; state/latest is what this unit wires up."""
    catalogue = parse_catalogue(
        {
            "data": {
                "attributesGroups": [
                    _group(
                        "More",
                        {"key": "pv2Voltage", "unit": "V", "isStateAttribute": True},
                        {"key": "batteryVoltage", "unit": "V", "isStateAttribute": True},
                        {
                            "key": "maximumChargingCurrentSetting",
                            "unit": "A",
                            "isConfigAttribute": True,
                            "isWritableConfigAttribute": True,
                        },
                    )
                ]
            }
        }
    )

    specs = build_specs(catalogue, 24, {"batteryVoltage"})

    # Single-MPPT unit: pv2 never appears in its state stream.
    assert "pv2Voltage" not in specs
    assert "batteryVoltage" in specs
    # Settings are proven by the settings cache, not by the state stream.
    assert "maximumChargingCurrentSetting" in specs


def test_without_a_probe_every_attribute_is_kept():
    catalogue = parse_catalogue(
        {
            "data": {
                "attributesGroups": [
                    _group("More", {"key": "pv2Voltage", "unit": "V", "isStateAttribute": True})
                ]
            }
        }
    )

    assert "pv2Voltage" in build_specs(catalogue, 24, None)


def test_device_definitions_forward_the_display_filter():
    """Regression: the platform used to call build_specs() without the filter.

    The specs were correct, but ``_device_definitions`` never passed the
    supported-key set through, so the catalogue created entities for attributes
    the portal does not display (pv2 on a single-MPPT unit).
    """
    from custom_components.solar_of_things.sensor import _device_specs

    catalogue = parse_catalogue(
        {
            "data": {
                "attributesGroups": [
                    _group(
                        "More",
                        {"key": "pv2Voltage", "unit": "V", "isStateAttribute": True},
                        {"key": "batteryVoltage", "unit": "V", "isStateAttribute": True},
                    )
                ]
            }
        }
    )

    specs = _device_specs(catalogue, 24, {"batteryVoltage"})

    assert "pv2Voltage" not in specs
    assert "batteryVoltage" in specs
    assert specs["batteryVoltage"].unit == "V"


def test_setting_not_shown_in_the_app_is_not_a_control():
    """outputModeSetting: accepted by the device, hidden by the portal."""
    spec = classify(
        _attr(
            key="outputModeSetting",
            is_config=True,
            is_writable=True,
            enum_values=(("0", "A"), ("1", "B")),
            render_in=0,
        )
    )

    assert spec is None


def test_setting_shown_in_device_settings_becomes_a_control():
    spec = classify(
        _attr(
            key="maximumChargingCurrentSetting",
            unit="A",
            is_config=True,
            is_writable=True,
            render_in=65536,
        )
    )

    assert spec is not None
    assert spec.platform == PLATFORM_NUMBER


def test_missing_samples_keep_the_last_known_value():
    from custom_components.solar_of_things.catalogue import merge_sticky

    previous = {"pvPower": 0.0, "batteryCapacity": 95.0, "batteryVoltage": 26.0}
    fresh = {"batteryVoltage": 25.8}

    merged = merge_sticky(previous, fresh)

    assert merged["batteryVoltage"] == 25.8      # nowa probka wygrywa
    assert merged["pvPower"] == 0.0              # brak probki -> poprzednia wartosc
    assert merged["batteryCapacity"] == 95.0


def test_explicit_none_does_not_erase_a_value():
    from custom_components.solar_of_things.catalogue import merge_sticky

    assert merge_sticky({"busVoltage": 410.0}, {"busVoltage": None})["busVoltage"] == 410.0


def test_unitless_state_attribute_becomes_a_sensor():
    """Flags, modes and counters are readings even without a unit."""
    spec = classify(_attr(key="batteryNumberInSeries", is_state=True))

    assert spec is not None
    assert spec.platform == PLATFORM_SENSOR
    assert spec.unit is None


def test_unitless_enum_state_attribute_carries_its_labels():
    spec = classify(
        _attr(
            key="batteryStatus",
            is_state=True,
            enum_values=(("0", "Normal"), ("1", "Alarm")),
        )
    )

    assert spec is not None
    assert spec.device_class == "enum"
    assert spec.options == ("Normal", "Alarm")
    assert dict(spec.choices) == {"0": "Normal", "1": "Alarm"}


def test_enum_settings_become_controls_without_an_allow_list():
    """Current policy, recorded so a change is a decision and not an accident.

    Enum settings are published as select/switch purely on the catalogue's
    say-so — rated voltage and frequency included.  There is no guard in front
    of them; adding one later means updating this test.
    """
    spec = classify(
        _attr(
            key="ratedVoltageSetting",
            is_config=True,
            is_writable=True,
            enum_values=(("0", "230"), ("1", "120"), ("2", "220")),
            render_in=65536,
        )
    )

    assert spec is not None
    assert spec.platform == PLATFORM_SELECT
    assert spec.read_only is False


def test_disabled_matchers_cover_groups_and_prefixes():
    """One structure decides both: the BMS group and the tqf counters."""
    from custom_components.solar_of_things.const import CATALOGUE_DISABLED_MATCHERS

    assert {kind for kind, _ in CATALOGUE_DISABLED_MATCHERS} == {"group", "prefix"}

    bms = classify(_attr(key="bmsChargeVoltageLimit", group="BMS Status", is_state=True))
    assert bms is not None and bms.enabled_default is False

    tqf = classify(_attr(key="tqfDailyElectricityGeneration", unit="kWh", is_state=True))
    assert tqf is not None and tqf.enabled_default is False

    plain = classify(_attr(key="batteryVoltage", unit="V", is_state=True))
    assert plain is not None and plain.enabled_default is True
