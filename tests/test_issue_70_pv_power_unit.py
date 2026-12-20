"""#70: PowMr POW-ECO-6KW time-series PV power is kW, sensors are W.

Energy-flow capture from the reporter (2026-12-20) tags the same keys kW:
pvInputPower 1.264 kW, pv2InputPower 0.81 kW, generationPower 2.074 kW.
The time-series endpoint sends the same numbers with no unit, so the scale
must come from the energy-flow tag.  Victor 19.2 (#9) tags them W and its
time-series is W, so a tag-driven scale keeps it unchanged.
"""

from __future__ import annotations

import pytest

from custom_components.solar_of_things.api import SolarOfThingsAPI


def _tag(value, unit):
    return {"unit": unit, "value": value}


POW_ECO_FLOW = {
    "pvInputPower": _tag(1.264, "kW"),
    "pv2InputPower": _tag(0.81, "kW"),
    "pv3InputPower": _tag(0, "kW"),
    "generationPower": _tag(2.074, "kW"),
    "acOutputActivePower": _tag(1.151, "kW"),
    "GridPower": _tag(-0.617, "kW"),
    "batteryCapacity": _tag(100, "%"),
    "batteryVoltage": _tag(58.2, "V"),
}

VICTOR_FLOW = {
    "pvInputPower": _tag(538, "W"),
    "pv2InputPower": _tag(2021, "W"),
    "generationPower": _tag(2.559, "kW"),
    "acOutputActivePower": _tag(0.091, "kW"),
}


@pytest.fixture
def api_factory():
    def _factory(history_fields, flow_fields=None, flow_error=None):
        api = SolarOfThingsAPI(iot_token="test-token")
        api._ensure_token_valid = lambda: None
        calls = {"time_series": 0, "energy_flow": 0}

        def fake_post(path, payload, **kwargs):
            calls["time_series"] += 1
            return {"code": 0, "data": {"payload": {"fields": history_fields}}}

        def fake_get(path, params, **kwargs):
            calls["energy_flow"] += 1
            if flow_error is not None:
                raise flow_error
            return {
                "code": 0,
                "data": {"deviceAttributeState": {"fields": flow_fields or {}}},
            }

        api._post = fake_post
        api._get = fake_get
        return api, calls

    return _factory


def _history(pv1, pv2, ac):
    return {
        "pvInputPower": [pv1],
        "pv2InputPower": [pv2],
        "acOutputActivePower": [ac],
        "batteryVoltage": [58.2],
        "batteryDischargeCurrent": [0.0],
        "batteryChargingCurrent": [0.0],
        "feedInPower": [0],
        "batteryCapacity": [100],
    }


def test_70_pow_eco_kw_pv_power_is_converted_to_w(api_factory) -> None:
    api, _ = api_factory(_history(1.264, 0.81, 1.151), POW_ECO_FLOW)
    result = api.fetch_latest_data("device-1")

    assert result["pv1InputPower"] == pytest.approx(1264.0)
    assert result["pv2InputPower"] == pytest.approx(810.0)
    assert result["pvInputPower"] == pytest.approx(2074.0)  # = generationPower
    assert result["acOutputActivePower"] == pytest.approx(1151.0)


def test_70_unit_lookup_adds_no_energy_flow_calls(api_factory) -> None:
    """The PV unit lookup is one energy-flow call for the life of the API.

    On this branch there is no per-poll extras fetch any more — entities come
    from the catalogue, so nothing else reads the energy flow between polls —
    and the unit lookup is cached, so three polls cost one call in total.
    """
    api, calls = api_factory(_history(1.264, 0.81, 1.151), POW_ECO_FLOW)
    for poll in (1, 2, 3):
        result = api.fetch_latest_data("device-1")
        assert result["pvInputPower"] == pytest.approx(2074.0)
        assert calls["energy_flow"] == 1


def test_70_no_extras_device_pays_one_lookup_total(api_factory) -> None:
    """Without extras, the unit lookup is one call for the life of the API."""
    flow = {k: v for k, v in VICTOR_FLOW.items() if k != "generationPower"}
    api, calls = api_factory(_history(538, 2021, 0.091), flow)
    api.fetch_latest_data("device-1")
    api.fetch_latest_data("device-1")
    assert calls["energy_flow"] == 1


def test_70_victor_w_tagged_pv_is_unchanged(api_factory) -> None:
    api, _ = api_factory(_history(538, 2021, 0.091), VICTOR_FLOW)
    result = api.fetch_latest_data("device-1")

    assert result["pv1InputPower"] == 538.0
    assert result["pv2InputPower"] == 2021.0
    assert result["pvInputPower"] == 2559.0


def test_70_untagged_pv_keeps_historic_w(api_factory) -> None:
    api, _ = api_factory(_history(100, 50, 1.2), {"bmsSOC": 1})
    result = api.fetch_latest_data("device-1")

    assert result["pvInputPower"] == 150.0
    assert result["pv1InputPower"] == 100.0


def test_70_lookup_failure_keeps_w_and_retries(api_factory) -> None:
    api, calls = api_factory(
        _history(100, 50, 1.2), flow_error=RuntimeError("network down")
    )
    result = api.fetch_latest_data("device-1")

    assert result["pvInputPower"] == 150.0
    assert "device-1" not in api._pv_power_scale  # not cached → retried
