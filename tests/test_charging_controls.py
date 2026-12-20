"""Tests for the charging current and schedule window controls.

The windows are the only settings this integration sends as a string, and the
device accepts them in exactly one shape: eleven characters, two ends joined by
a tilde. A malformed value is refused before it reaches the API, because the
write endpoint answers a bare error code with no hint about the expected format.
"""
from __future__ import annotations

from custom_components.solar_of_things.api import SolarOfThingsAPI, resolve_setting_key
from custom_components.solar_of_things.catalogue import classify, parse_catalogue
from custom_components.solar_of_things.const import (
    CATALOGUE_LIMITS,
    CATALOGUE_RENDER_SETTINGS,
    CATALOGUE_WINDOW_KEYS,
    DOMAIN,
)
from custom_components.solar_of_things.text import (
    WINDOWS,
    SolarOfThingsWindowText,
    is_valid_window,
)

DEVICE_SETTINGS = {
    "acChargingTime": {"key": "acChargingTime", "value": "00:00~01:00", "valueDisplay": "00:00~01:00"},
    "batteryEnergyGridFeedingTime": {"key": "batteryEnergyGridFeedingTime", "value": "00:00~00:00"},
    "maximumChargingCurrentSetting": {"key": "maximumChargingCurrentSetting", "value": 50},
    "maximumMainsChargingCurrentSetting": {"key": "maximumMainsChargingCurrentSetting", "value": 90},
}


class _Coordinator:
    """Just enough coordinator for an entity to be constructed offline."""

    def __init__(self, data=None, success: bool = True) -> None:
        self.data = data if data is not None else {}
        self.last_update_success = success

    async def async_request_refresh(self) -> None:
        return None


def test_window_accepts_the_documented_shape():
    for value in ("00:00~00:00", "07:00~15:00", "23:59~00:00", "13:30~16:45"):
        assert is_valid_window(value), value


def test_window_rejects_everything_else():
    for value in ("", "7:00~15:00", "07:00-15:00", "24:00~00:00", "07:60~15:00",
                  "07:00 ~ 15:00", "07:00~15:00 ", None):
        assert not is_valid_window(value), value


def test_canonical_keys_are_present_on_this_device_shape():
    for key in DEVICE_SETTINGS:
        assert resolve_setting_key(DEVICE_SETTINGS, key) == key


def test_missing_setting_reports_unavailable_not_a_failed_write():
    # issue #18: a device that does not expose the setting under any known name
    # must not offer a control that is guaranteed to fail.
    assert resolve_setting_key({"somethingElse": {}}, "acChargingTime") is None


def _api_with_recorder():
    """An API instance whose write is recorded instead of sent."""
    api = object.__new__(SolarOfThingsAPI)
    sent: dict[str, object] = {}

    def record(device_id, key, value):
        sent.update(device_id=device_id, key=key, value=value)

    api._write_setting = record  # type: ignore[method-assign]
    return api, sent


def test_charging_window_is_sent_as_one_string():
    api, sent = _api_with_recorder()
    api.set_charging_window("dev1", "07:00~15:00")
    assert sent == {"device_id": "dev1", "key": "acChargingTime", "value": "07:00~15:00"}


def test_feeding_window_uses_its_own_key():
    api, sent = _api_with_recorder()
    api.set_grid_feeding_window("dev1", "00:00~00:00")
    assert sent["key"] == "batteryEnergyGridFeedingTime"


def test_currents_are_sent_as_integers():
    api, sent = _api_with_recorder()
    api.set_max_charging_current("dev1", 50)
    assert sent == {
        "device_id": "dev1",
        "key": "maximumChargingCurrentSetting",
        "value": 50,
    }
    api.set_max_mains_charging_current("dev1", 90)
    assert sent["key"] == "maximumMainsChargingCurrentSetting"
    assert sent["value"] == 90


# ─── The controls themselves ──────────────────────────────────────────────────

def _control_spec(key: str, unit: str):
    """The spec the catalogue produces for one writable setting."""
    payload = {
        "code": 0,
        "data": {
            "attributesGroups": [
                {
                    "name": "Device Settings",
                    "attributes": [
                        {
                            "key": key,
                            "nameDisplay": key,
                            "unit": unit,
                            "isConfigAttribute": True,
                            "isWritableConfigAttribute": True,
                            "renderIn": CATALOGUE_RENDER_SETTINGS,
                        }
                    ],
                }
            ]
        },
    }
    spec = classify(parse_catalogue(payload).attributes[0])
    assert spec is not None, f"{key} did not become an entity"
    return spec


def test_the_charging_currents_become_number_controls():
    for key in ("maximumChargingCurrentSetting", "maximumMainsChargingCurrentSetting"):
        spec = _control_spec(key, "A")
        assert spec.platform == "number"
        assert spec.unit == "A"
        assert spec.limits == (0, 200, 1)


def test_the_windows_never_become_a_second_control():
    # The static text entities own these two keys; the catalogue must classify
    # them as text so nothing creates a duplicate slider or sensor.
    for key in CATALOGUE_WINDOW_KEYS:
        spec = _control_spec(key, "~")
        assert spec.platform == "text"


def test_the_static_windows_cover_every_window_key():
    assert {window["setting_key"] for window in WINDOWS} == set(CATALOGUE_WINDOW_KEYS)


def test_the_currents_have_a_validated_range():
    for key in ("maximumChargingCurrentSetting", "maximumMainsChargingCurrentSetting"):
        assert key in CATALOGUE_LIMITS


def _window(window, settings=None):
    return SolarOfThingsWindowText(
        object.__new__(SolarOfThingsAPI),
        _Coordinator({"settings": settings or {}, "device_meta": {}}),
        "station",
        "device",
        "Inverter",
        window,
    )


def test_the_new_windows_are_unavailable_without_their_setting():
    entity = _window(WINDOWS[0])
    assert entity.available is False
    assert entity.native_value is None


def test_the_new_windows_read_their_value_when_present():
    entity = _window(WINDOWS[0], {"acChargingTime": {"value": "07:00~15:00"}})
    assert entity.available is True
    assert entity.native_value == "07:00~15:00"


def test_a_device_with_no_windows_is_set_up_without_an_exception():
    # Every device gets the text entities; a unit that exposes neither window
    # must simply show them unavailable instead of failing setup.
    for window in WINDOWS:
        entity = _window(window, {"batteryChargeLimit": {"value": 80}})
        assert entity.available is False
