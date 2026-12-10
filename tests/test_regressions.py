"""Regression guards for entities that existed before the catalogue work.

The catalogue decides which entities exist now, but the ones users already have
must survive unchanged: a different unique id makes Home Assistant create a
second entity and leave the old one orphaned, a dropped platform removes
entities, and a changed write key points a control at a setting the device does
not have.

Everything here is written against the catalogue-driven code and asserts the
*old* contract, so a later change to classification or naming fails here instead
of silently duplicating somebody's registry.
"""
from __future__ import annotations

import importlib
import json
import pathlib
from typing import Any

import pytest

from custom_components.solar_of_things import PLATFORMS
from custom_components.solar_of_things.api import SolarOfThingsAPI, resolve_setting_key
from custom_components.solar_of_things.catalogue import (
    build_specs,
    derived_specs,
    parse_catalogue,
    unique_suffix,
)
from custom_components.solar_of_things.const import (
    CATALOGUE_RENDER_SETTINGS,
    DOMAIN,
    SETTING_KEY_ALIASES,
)

_ORIGINAL_MODULES = ("sensor", "number", "select", "switch", "device", "util", "api", "const")


def _attr(**overrides: Any) -> dict[str, Any]:
    """One catalogue attribute, shaped as the portal sends it."""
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
    }
    base.update(overrides)
    return base


def _catalogue(*attributes: dict[str, Any]):
    return parse_catalogue(
        {"code": 0, "data": {"attributesGroups": [{"name": "G", "attributes": list(attributes)}]}}
    )


def _spec(key: str, unit: str, *, state: bool = False, config: bool = False, writable: bool = False):
    catalogue = _catalogue(
        _attr(
            key=key,
            unit=unit,
            isStateAttribute=state,
            isConfigAttribute=config,
            isWritableConfigAttribute=writable,
        )
    )
    specs = build_specs(catalogue, None, None)
    assert key in specs, f"{key} did not become an entity"
    return specs[key]


def _api_recording():
    api = object.__new__(SolarOfThingsAPI)
    sent: dict[str, object] = {}

    def record(device_id, key, value):
        sent.update(device_id=device_id, key=key, value=value)

    api._write_setting = record  # type: ignore[method-assign]
    return api, sent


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


# ─── The controls that already existed ────────────────────────────────────────

@pytest.mark.parametrize(
    ("key", "suffix", "unit", "limits"),
    [
        ("batteryChargeLimit", "battery_charge_limit", "%", (0, 100, 1)),
        ("batteryDischargeLimit", "battery_discharge_limit", "%", (0, 100, 1)),
        ("gridChargeLimit", "grid_charge_limit", "W", (0, 5000, 100)),
    ],
)
def test_legacy_controls_keep_their_unique_id_and_range(key, suffix, unit, limits):
    spec = _spec(key, unit, config=True, writable=True)

    # The control platforms always used snake_case suffixes; the catalogue
    # names the same setting in camelCase.  Slugging keeps the registry entry.
    assert unique_suffix(spec.key) == suffix
    assert spec.platform == "number"
    assert spec.unit == unit
    assert spec.limits == limits


def test_a_setting_without_a_known_range_is_not_a_control():
    # An unvalidated range must never become a slider: the catalogue is the
    # whole protocol, so a firmware we have never seen would otherwise grow a
    # control nobody checked.
    spec = _spec("someUnknownSetting", "%", config=True, writable=True)

    assert spec.read_only is True


def test_setting_aliases_are_untouched():
    aliases = SETTING_KEY_ALIASES["outputSourcePrioritySetting"]
    assert resolve_setting_key({"setOutputSourcePriority": {}}, "outputSourcePrioritySetting") == aliases[-1]
    assert resolve_setting_key({"none": {}}, "batteryChargeLimit") is None


def test_existing_setters_still_write_the_same_keys():
    api, sent = _api_recording()
    api.set_battery_charge_limit("dev", 80)
    assert sent == {"device_id": "dev", "key": "batteryChargeLimit", "value": 80}

    api.set_battery_discharge_limit("dev", 20)
    assert sent == {"device_id": "dev", "key": "batteryDischargeLimit", "value": 20}

    api.set_grid_charge_limit("dev", 500)
    assert sent == {"device_id": "dev", "key": "gridChargeLimit", "value": 500}


# ─── The readings that already existed ───────────────────────────────────────

def test_the_derived_readings_are_still_offered():
    specs = derived_specs()
    for key in ("pvInputPower", "acOutputActivePower", "batteryPower", "batterySOC",
                "gridPower", "loadPower"):
        assert key in specs, f"derived reading {key} disappeared"


def test_a_catalogue_reading_keeps_the_raw_key_as_its_identity():
    # Sensor unique ids were always the raw key, camelCase included.
    for key, unit in (("pvInputPower", "W"), ("batteryVoltage", "V")):
        assert _spec(key, unit, state=True).key == key


def test_a_setting_the_portal_hides_is_still_skipped():
    # renderIn 0 means the app shows it nowhere: parallel-mode and dual-output
    # switches on a unit that supports neither.  Readings are filtered by the
    # display list instead, which the next test covers.
    catalogue = _catalogue(
        _attr(
            key="outputModeSetting",
            unit="",
            isConfigAttribute=True,
            isWritableConfigAttribute=True,
            renderIn=0,
        )
    )
    assert build_specs(catalogue, None, None) == {}


def test_the_display_list_still_filters():
    # A field the portal never shows for this unit must not become a sensor
    # just because the protocol defines it.
    catalogue = _catalogue(
        _attr(key="pv2Voltage", unit="V", isStateAttribute=True),
        _attr(key="batteryVoltage", unit="V", isStateAttribute=True),
    )
    specs = build_specs(catalogue, None, {"batteryVoltage"})
    assert list(specs) == ["batteryVoltage"]
