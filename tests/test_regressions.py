"""Regression guards for the code around the charging-controls change.

Adding a platform and two number entities touches setup for every entity that
already existed: a renamed unique id would duplicate or orphan what users have
in their registries, a dropped platform would remove entities, and a changed
write key would silently point at a setting the device does not have.

Everything in this file is written against the code as it was *before* the
change, so it runs green on both sides of it: on `main` it records what must
keep working, and on the branch it proves nothing moved. Keep it that way —
nothing here may import the new `text` platform or the new entities.
"""
from __future__ import annotations

import importlib
import json
import pathlib

import pytest

from custom_components.solar_of_things import PLATFORMS
from custom_components.solar_of_things.api import SolarOfThingsAPI, resolve_setting_key
from custom_components.solar_of_things.const import DOMAIN, SETTING_KEY_ALIASES
from custom_components.solar_of_things.number import (
    SolarOfThingsBatteryChargeLimitNumber,
    SolarOfThingsBatteryDischargeLimitNumber,
    SolarOfThingsGridChargeLimitNumber,
)

_ORIGINAL_MODULES = ("sensor", "number", "select", "switch", "device", "util", "api", "const")


class _Coordinator:
    """Just enough coordinator for an entity to be constructed offline."""

    def __init__(self, data=None, success: bool = True) -> None:
        self.data = data if data is not None else {}
        self.last_update_success = success

    async def async_request_refresh(self) -> None:
        return None


def _api_recording():
    """An API instance whose write is recorded instead of sent."""
    api = object.__new__(SolarOfThingsAPI)
    sent: dict[str, object] = {}

    def record(device_id, key, value):
        sent.update(device_id=device_id, key=key, value=value)

    api._write_setting = record  # type: ignore[method-assign]
    return api, sent


def _number(cls, settings=None):
    return cls(
        object.__new__(SolarOfThingsAPI),
        _Coordinator({"settings": settings or {}, "device_meta": {}}),
        "station",
        "device",
        "Inverter",
    )


# ─── Platforms and modules ────────────────────────────────────────────────────

def test_the_original_platforms_are_still_forwarded():
    values = [platform.value for platform in PLATFORMS]
    for original in ("sensor", "number", "select", "switch"):
        assert original in values, f"{original} platform was dropped"
    assert len(values) == len(set(values)), "a platform is listed twice"


@pytest.mark.parametrize("module_name", _ORIGINAL_MODULES)
def test_every_original_module_still_imports_and_sets_up(module_name):
    module = importlib.import_module(f"custom_components.solar_of_things.{module_name}")
    if module_name in ("sensor", "number", "select", "switch"):
        assert callable(getattr(module, "async_setup_entry"))


def test_the_change_adds_no_requirement():
    manifest = json.loads(
        (
            pathlib.Path(__file__).parent.parent
            / "custom_components"
            / "solar_of_things"
            / "manifest.json"
        ).read_text()
    )
    assert manifest["requirements"] == ["pycryptodome>=3.9.0"]
    assert manifest["domain"] == DOMAIN


# ─── The entities that already existed ────────────────────────────────────────

@pytest.mark.parametrize(
    ("cls", "suffix"),
    [
        (SolarOfThingsBatteryChargeLimitNumber, "battery_charge_limit"),
        (SolarOfThingsBatteryDischargeLimitNumber, "battery_discharge_limit"),
        (SolarOfThingsGridChargeLimitNumber, "grid_charge_limit"),
    ],
)
def test_existing_number_entities_keep_their_unique_ids(cls, suffix):
    # A changed unique id does not migrate: HA creates a second entity and the
    # user's automations keep pointing at the old one.
    assert _number(cls).unique_id == f"{DOMAIN}_station_device_{suffix}"


def test_existing_number_limits_are_unchanged():
    charge = _number(SolarOfThingsBatteryChargeLimitNumber)
    assert (charge.native_min_value, charge.native_max_value, charge.native_step) == (0, 100, 1)
    assert charge.native_unit_of_measurement == "%"

    grid = _number(SolarOfThingsGridChargeLimitNumber)
    assert (grid.native_min_value, grid.native_max_value, grid.native_step) == (0, 5000, 100)
    assert grid.native_unit_of_measurement == "W"


def test_existing_numbers_still_read_the_settings_cache():
    entity = _number(SolarOfThingsBatteryChargeLimitNumber, {"batteryChargeLimit": {"value": 55}})
    assert entity.native_value == 55.0
    assert entity.available is True


def test_existing_numbers_report_unavailable_when_the_device_lacks_the_setting():
    # issue #18: a control the device does not expose must not offer a write
    # that is guaranteed to fail.
    entity = _number(SolarOfThingsBatteryChargeLimitNumber, {"somethingElse": {"value": 1}})
    assert entity.available is False


def test_existing_setters_still_write_the_same_keys():
    api, sent = _api_recording()
    api.set_battery_charge_limit("dev", 80)
    assert sent == {"device_id": "dev", "key": "batteryChargeLimit", "value": 80}

    api.set_battery_discharge_limit("dev", 20)
    assert sent == {"device_id": "dev", "key": "batteryDischargeLimit", "value": 20}

    api.set_grid_charge_limit("dev", 500)
    assert sent == {"device_id": "dev", "key": "gridChargeLimit", "value": 500}


def test_setting_aliases_are_untouched():
    # The firmware that exposes the same control under another name must keep
    # resolving exactly as before.
    assert "setOutputSourcePriority" in SETTING_KEY_ALIASES["outputSourcePrioritySetting"]
    assert resolve_setting_key({"setOutputSourcePriority": {}}, "outputSourcePrioritySetting") == "setOutputSourcePriority"
    assert resolve_setting_key({"none": {}}, "batteryChargeLimit") is None
