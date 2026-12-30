"""A stale feedInPower must not survive Grid Feed-In being off.

Values from the owner's Sumry inverter: 1015 W reported for months after
feed-in was switched off, with about 200 W of real load.
"""

from __future__ import annotations

import pytest

from custom_components.solar_of_things.api import SolarOfThingsAPI


def _read(settings):
    api = SolarOfThingsAPI.__new__(SolarOfThingsAPI)
    api._flow_cache = {}
    api._no_energy_flow = set()
    api._fetch_time_series_values = lambda device: {
        "feedInPower": 1015.0, "acOutputActivePower": 201.0, "pvInputPower": 0.0,
        "batteryVoltage": 26.6, "batteryDischargeCurrent": 0.0,
        "batteryChargingCurrent": 0.0, "batterySOC": 100.0,
    }
    api.fetch_energy_flow = lambda device: {}
    api._fetch_extras = lambda device, fields: {}
    return api.fetch_latest_data("d", settings)


@pytest.mark.parametrize("key", ["batteryPowerLimitingSetting", "feedPowerToGrid"])
def test_feed_in_off_zeroes_the_stale_value(key) -> None:
    values = _read({key: {"value": "0"}})
    assert values["feedInPower"] == 0
    assert values["gridPower"] == 201.0


@pytest.mark.parametrize("settings", [{"batteryPowerLimitingSetting": {"value": 1}}, {}, None])
def test_feed_in_on_or_unknown_is_untouched(settings) -> None:
    values = _read(settings)
    assert values["feedInPower"] == 1015.0
    assert values["gridPower"] == 1216.0
