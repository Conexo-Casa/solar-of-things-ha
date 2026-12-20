"""Config flow: the auth-mode menu and the IOT-token path, against real HA.

The password path and station picker are covered in
test_config_flow_station_picker.py.
"""
from __future__ import annotations

from unittest.mock import patch

import pytest
from homeassistant import config_entries, data_entry_flow
from homeassistant.core import HomeAssistant

from custom_components.solar_of_things.const import DOMAIN

API = "custom_components.solar_of_things.api.SolarOfThingsAPI"
TOKEN_INPUT = {
    "iot_token": "test_token",
    "station_id": "876543210987654321",
    "time_zone": "Asia/Manila",
}


@pytest.fixture(autouse=True)
def _custom(enable_custom_integrations):
    yield


async def _start(hass: HomeAssistant):
    return await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )


async def test_user_step_shows_auth_mode_menu(hass: HomeAssistant) -> None:
    result = await _start(hass)
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["step_id"] == "user"


async def test_auth_mode_routes_to_password_and_token(hass: HomeAssistant) -> None:
    result = await _start(hass)
    password = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"auth_mode": "password"}
    )
    assert password["step_id"] == "password"

    result = await _start(hass)
    token = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"auth_mode": "token"}
    )
    assert token["step_id"] == "token"


async def _to_token(hass: HomeAssistant):
    result = await _start(hass)
    return await hass.config_entries.flow.async_configure(
        result["flow_id"], {"auth_mode": "token"}
    )


async def test_token_cannot_connect(hass: HomeAssistant) -> None:
    with patch(f"{API}.test_connection", return_value=False):
        form = await _to_token(hass)
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], TOKEN_INPUT
        )
    assert result["type"] == data_entry_flow.FlowResultType.FORM
    assert result["errors"] == {"base": "cannot_connect"}


async def test_token_success_creates_entry(hass: HomeAssistant) -> None:
    with patch(f"{API}.test_connection", return_value=True), patch(
        "custom_components.solar_of_things.async_setup_entry", return_value=True
    ):
        form = await _to_token(hass)
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], TOKEN_INPUT
        )
    assert result["type"] == data_entry_flow.FlowResultType.CREATE_ENTRY
    assert result["title"] == "Solar Station 876543210987654321"
    assert result["data"]["iot_token"] == "test_token"
    assert result["data"]["station_id"] == "876543210987654321"


async def test_token_same_station_twice_aborts(hass: HomeAssistant) -> None:
    with patch(f"{API}.test_connection", return_value=True), patch(
        "custom_components.solar_of_things.async_setup_entry", return_value=True
    ):
        form = await _to_token(hass)
        await hass.config_entries.flow.async_configure(form["flow_id"], TOKEN_INPUT)
        form = await _to_token(hass)
        result = await hass.config_entries.flow.async_configure(
            form["flow_id"], TOKEN_INPUT
        )
    assert result["type"] == data_entry_flow.FlowResultType.ABORT
    assert result["reason"] == "already_configured"
