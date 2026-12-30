"""#60 (HPVINV08 / MH2081759) and #64 (TTNergy).

Keys and values from the reporters' configs/cache/get captures and, for the
output mode numbering, the #60 reporter's test on the inverter.
"""

from __future__ import annotations

from types import SimpleNamespace

from custom_components.solar_of_things.api import (
    SolarOfThingsAPI,
    output_modes,
    resolve_setting_key,
)
from custom_components.solar_of_things.select import SolarOfThingsOperatingModeSelect
from custom_components.solar_of_things.switch import SolarOfThingsBackupModeSwitch

HPVINV08 = {
    "outputSourcePrioritySetting": {"value": 0, "valueDisplay": "SUB"},
    "chargerPrioritySetting": {"value": 1, "valueDisplay": "SNU"},
}
TTNERGY = {
    "outputSourcePrioritySetting": {"value": 1, "valueDisplay": "SUB"},
    "chargerSourcePrioritySetting": {"value": "0", "valueDisplay": "CSO"},
    "setMaxChargingCurrent": {"value": "30"},
    "setUtilityMaxChargingCurrent": {"value": "30"},
    "lcdBacklightSetting": {"value": 0},
}
SUB, SBU = "Solar First (SUB)", "Solar+Battery First (SBU)"


def _writes():
    api = SolarOfThingsAPI.__new__(SolarOfThingsAPI)
    sent = []
    api._write_setting = lambda device, key, value: sent.append((key, value))
    return api, sent


def _entity(cls, settings):
    ent = cls.__new__(cls)
    ent.coordinator = SimpleNamespace(data={"settings": settings})
    return ent


def test_60_output_modes_use_the_inverters_numbering() -> None:
    api, sent = _writes()
    api.set_operating_mode("d", SUB, HPVINV08)
    api.set_operating_mode("d", SBU, HPVINV08)
    assert [v for _, v in sent] == [0, 1]
    select = _entity(SolarOfThingsOperatingModeSelect, HPVINV08)
    assert select.current_option == SUB
    assert "Utility First (USO)" not in select.options


def test_60_backup_mode_never_selects_feed_in() -> None:
    api, sent = _writes()
    api.set_backup_mode("d", True, HPVINV08)
    api.set_backup_mode("d", False, HPVINV08)
    assert [v for _, v in sent] == [1, 0]
    switch = _entity(SolarOfThingsBackupModeSwitch, HPVINV08)
    assert switch.is_on is False


def test_60_charger_priority_resolves() -> None:
    api, sent = _writes()
    api.set_battery_priority("d", "Solar First (SNU)", HPVINV08)
    assert sent == [("chargerPrioritySetting", 1)]


def test_other_firmware_keeps_the_old_numbering() -> None:
    api, sent = _writes()
    api.set_operating_mode("d", SBU, TTNERGY)
    api.set_backup_mode("d", True, TTNERGY)
    api.set_backup_mode("d", False, TTNERGY)
    assert [v for _, v in sent] == [2, 2, 1]
    assert output_modes(None) == output_modes(TTNERGY)


def test_64_current_keys_and_backlight() -> None:
    assert resolve_setting_key(TTNERGY, "maxTotalChargeCurrentSetting") == "setMaxChargingCurrent"
    assert resolve_setting_key(TTNERGY, "maximumMainsChargingCurrentSetting") == "setUtilityMaxChargingCurrent"
    assert resolve_setting_key(TTNERGY, "maximumChargingCurrentSetting") is None
    api, sent = _writes()
    api.set_lcd_backlight("d", True, TTNERGY)
    assert sent == [("lcdBacklightSetting", 1)]


def test_canonical_current_keys_still_win() -> None:
    for key in ("maximumChargingCurrentSetting", "maximumMainsChargingCurrentSetting",
                "maxTotalChargeCurrentSetting"):
        assert resolve_setting_key({key: {}}, key) == key
