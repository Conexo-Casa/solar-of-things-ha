"""The migration test: does an existing install keep what it had?

Before this change, entities were a hand-written table — 15 device sensors,
7 station sensors, five enum controls, three numbers and two text windows — each
with a unique id in a fixed shape.  Now they come from the device's own
attribute list, so the risk is not "does the new model work" but "does it still
answer to the same unique ids", because a changed unique id makes Home
Assistant create a second entity and leave the first one orphaned, with the
recorder history and every automation still attached to the orphan.

The lists below are frozen from the code as it was before the change.  They are
deliberately literal: this file is the contract, not a description of the
current implementation.
"""
from __future__ import annotations

from typing import Any

import pytest

from custom_components.solar_of_things.api import SolarOfThingsAPI
from custom_components.solar_of_things.catalogue import (
    build_specs,
    derived_specs,
    parse_catalogue,
    station_specs,
    unique_suffix,
)
from custom_components.solar_of_things.const import (
    CATALOGUE_RENDER_SETTINGS,
    DOMAIN,
)

#: Sensors that existed before, split by where the new model has to produce
#: them from.  Keys are frozen verbatim: they are the unique-id suffixes.
DERIVED_LEGACY_SENSORS = (
    "pvInputPower",
    "acOutputActivePower",
    "batteryPower",
    "batterySOC",
    "gridPower",
    "loadPower",
)
OPTIONAL_LEGACY_SENSORS = (
    "feedInPower",
    "pvInputVoltage",
    "pv2InputVoltage",
    "pv1InputPower",
    "pv2InputPower",
)
CATALOGUE_LEGACY_SENSORS = (
    "batteryVoltage",
    "batteryDischargeCurrent",
    "batteryChargingCurrent",
    "acInputVoltage",
)
STATION_LEGACY_SENSORS = (
    "monthly_pv_generated",
    "monthly_grid_import",
    "monthly_total_consumption",
    "monthly_solar_percentage",
    "daily_pv_generated",
    "yearly_pv_generated",
    "lifetime_pv_generated",
)

#: (catalogue key, unique-id suffix the entity already has, platform, unit)
LEGACY_CONTROLS = (
    ("batteryChargeLimit", "battery_charge_limit", "number", "%"),
    ("batteryDischargeLimit", "battery_discharge_limit", "number", "%"),
    ("gridChargeLimit", "grid_charge_limit", "number", "W"),
    ("maxTotalChargeCurrentSetting", "max_total_charge_current", "number", "A"),
    ("outputSourcePrioritySetting", "operating_mode", "select", ""),
    ("chargerSourcePrioritySetting", "battery_priority", "select", ""),
    ("acInputRangeSetting", "grid_charging", "switch", ""),
    ("batteryPowerLimitingSetting", "grid_feed_in", "switch", ""),
    ("acChargingTime", "ac_charging_window", "text", "~"),
    ("batteryEnergyGridFeedingTime", "grid_feeding_window", "text", "~"),
)

#: Method on the API that automations and scripts may call directly.
LEGACY_SETTERS = (
    "set_operating_mode",
    "set_battery_priority",
    "set_grid_charging",
    "set_grid_feed_in",
    "set_battery_charge_limit",
    "set_battery_discharge_limit",
    "set_grid_charge_limit",
    "set_max_total_charge_current",
)


def _attr(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "key": "sample",
        "nameDisplay": "Sample",
        "unit": "",
        "orderNumber": 0,
        "valueType": 1,
        "isStateAttribute": False,
        "isConfigAttribute": False,
        "isWritableConfigAttribute": False,
        "isReadableConfigAttribute": False,
        "renderIn": CATALOGUE_RENDER_SETTINGS,
        "enumValues": [],
    }
    base.update(overrides)
    return base


def _specs(*attributes: dict[str, Any]):
    catalogue = parse_catalogue(
        {"code": 0, "data": {"attributesGroups": [{"name": "G", "attributes": list(attributes)}]}}
    )
    return build_specs(catalogue, None, None)


def _control(key: str, unit: str, enum_values: int = 0):
    enums = [{"value": str(i), "text": f"v{i}"} for i in range(enum_values)]
    specs = _specs(
        _attr(
            key=key,
            unit=unit,
            isConfigAttribute=True,
            isWritableConfigAttribute=True,
            enumValues=enums,
        )
    )
    assert key in specs, f"{key} is no longer an entity"
    return specs[key]


# ─── Sensors ─────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("key", DERIVED_LEGACY_SENSORS)
def test_derived_sensors_are_still_created(key):
    specs = derived_specs()
    assert key in specs, f"derived reading {key} disappeared"
    # The sensor platform uses the key verbatim, so this *is* the unique id.
    assert specs[key].key == key


def test_optional_sensors_are_created_when_the_device_reports_them():
    # Without a probe the optional readings stay (an unknown device must not
    # lose entities); the probe then narrows them to what this unit reports.
    assert set(OPTIONAL_LEGACY_SENSORS) <= set(derived_specs())

    probed = derived_specs({"feedInPower"})
    assert "feedInPower" in probed
    for key in set(OPTIONAL_LEGACY_SENSORS) - {"feedInPower"}:
        assert key not in probed, f"{key} appeared although the device never reports it"

    nothing = derived_specs(set())
    for key in OPTIONAL_LEGACY_SENSORS:
        assert key not in nothing


@pytest.mark.parametrize("key", CATALOGUE_LEGACY_SENSORS)
def test_catalogue_sensors_keep_the_raw_key_as_their_identity(key):
    unit = "V" if "Voltage" in key else "A"
    specs = _specs(_attr(key=key, unit=unit, isStateAttribute=True))

    assert key in specs, f"catalogue sensor {key} disappeared"
    assert specs[key].key == key


@pytest.mark.parametrize("key", STATION_LEGACY_SENSORS)
def test_station_sensors_are_unchanged(key):
    specs = station_specs()
    assert key in specs, f"station sensor {key} disappeared"
    assert specs[key].key == key


# ─── Controls ────────────────────────────────────────────────────────────────

@pytest.mark.parametrize(("key", "suffix", "platform", "unit"), LEGACY_CONTROLS)
def test_every_legacy_control_keeps_its_unique_id(key, suffix, platform, unit):
    enum_values = 3 if platform == "select" else 2 if platform == "switch" else 0
    spec = _control(key, unit, enum_values)

    assert unique_suffix(spec.key) == suffix, (
        f"{key} would get a new unique id ({unique_suffix(spec.key)}), "
        f"orphaning the existing {suffix} entity"
    )
    assert spec.platform == platform
    assert spec.read_only is False, f"{key} would stop being writable"


def test_the_control_unique_id_shape_is_unchanged():
    # f"{DOMAIN}_{station}_{device}_{suffix}" — the shape every platform used.
    spec = _control("batteryChargeLimit", "%")
    assert f"{DOMAIN}_ST_DEV_{unique_suffix(spec.key)}" == (
        f"{DOMAIN}_ST_DEV_battery_charge_limit"
    )


def test_backup_mode_merged_into_the_mode_select_instead_of_duplicating_it():
    """One setting, one entity.

    The old integration had two entities on outputSourcePrioritySetting: the
    "Output Source Priority" select and a "Backup Mode (SBU Priority)" switch.
    The catalogue describes the setting once, so the switch is intentionally
    gone — the select keeps the value.  This test states that decision so it is
    not mistaken for an accident.
    """
    specs = _specs(
        _attr(
            key="outputSourcePrioritySetting",
            isConfigAttribute=True,
            isWritableConfigAttribute=True,
            enumValues=[{"value": "0", "text": "Utility First"},
                        {"value": "1", "text": "Solar First"},
                        {"value": "2", "text": "SBU"}],
        )
    )
    matching = [spec for spec in specs.values() if spec.key == "outputSourcePrioritySetting"]
    assert len(matching) == 1
    assert matching[0].platform == "select"


# ─── The write path automations may call ────────────────────────────────────

@pytest.mark.parametrize("method", LEGACY_SETTERS)
def test_legacy_api_setters_still_exist(method):
    assert callable(getattr(SolarOfThingsAPI, method, None)), (
        f"{method} disappeared; scripts and automations calling it break"
    )


def test_a_setting_that_loses_its_range_does_not_silently_stay_a_control():
    # If CATALOGUE_LIMITS ever drops one of the legacy ranges, the control must
    # fall back to read-only rather than offer an unvalidated write.
    spec = _specs(
        _attr(key="someUnknownSetting", unit="%", isConfigAttribute=True,
              isWritableConfigAttribute=True)
    )["someUnknownSetting"]
    assert spec.read_only is True
