"""#69: GRENADE-12KL1 (Gospower HM6494918) setting-key aliases.

Keys and current values from the reporter's configs/cache/get capture
(2026-12-20).  Each value matches what our controls send for the same mode.
"""

from __future__ import annotations

from types import SimpleNamespace

from custom_components.solar_of_things.api import resolve_setting_key
from custom_components.solar_of_things.number import (
    SolarOfThingsBatteryDischargeLimitNumber,
)


def _s(key, value, display):
    return {"key": key, "value": value, "valueDisplay": display}


GRENADE = {
    "outputSourcePrioirty": _s("outputSourcePrioirty", 2, "Solar Battery Utility"),
    "chargeSourcePrioirty": _s("chargeSourcePrioirty", 2, "Solar Only"),
    "acInputRange": _s("acInputRange", 0, "APL"),
    "feedPowerToGrid": _s("feedPowerToGrid", 0, "Disable"),
    "batteryCutOffSOC": _s("batteryCutOffSOC", 10, "10"),
    "batteryMaxChargeCurrent": _s("batteryMaxChargeCurrent", 60, "60"),
    "batteryMaxACChargeCurrent": _s("batteryMaxACChargeCurrent", 30, "30"),
}


def test_69_grenade_keys_resolve() -> None:
    assert resolve_setting_key(GRENADE, "outputSourcePrioritySetting") == "outputSourcePrioirty"
    assert resolve_setting_key(GRENADE, "chargerSourcePrioritySetting") == "chargeSourcePrioirty"
    assert resolve_setting_key(GRENADE, "acInputRangeSetting") == "acInputRange"
    assert resolve_setting_key(GRENADE, "batteryPowerLimitingSetting") == "feedPowerToGrid"
    assert resolve_setting_key(GRENADE, "batteryDischargeLimit") == "batteryCutOffSOC"


def test_69_amp_keys_drive_the_amp_sliders() -> None:
    assert resolve_setting_key(GRENADE, "maximumChargingCurrentSetting") == "batteryMaxChargeCurrent"
    assert resolve_setting_key(GRENADE, "maximumMainsChargingCurrentSetting") == "batteryMaxACChargeCurrent"


def test_69_amp_keys_are_not_mapped_to_percent_or_watt_sliders() -> None:
    # batteryMaxChargeCurrent / batteryMaxACChargeCurrent are amps: sending a
    # % or W slider value to them would be wrong.
    assert resolve_setting_key(GRENADE, "batteryChargeLimit") is None
    assert resolve_setting_key(GRENADE, "gridChargeLimit") is None


def _discharge(settings):
    ent = SolarOfThingsBatteryDischargeLimitNumber.__new__(
        SolarOfThingsBatteryDischargeLimitNumber
    )
    ent._attr_native_max_value = 100
    ent.coordinator = SimpleNamespace(data={"settings": settings})
    return ent


def test_69_cutoff_soc_slider_tops_out_at_90() -> None:
    assert _discharge(GRENADE).native_max_value == 90


def test_69_other_models_keep_100() -> None:
    other = {"batteryDischargeLimit": _s("batteryDischargeLimit", 20, "20")}
    assert _discharge(other).native_max_value == 100
