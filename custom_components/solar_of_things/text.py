"""Text platform for Solar of Things: the logger's schedule windows.

Two settings the device accepts only as a string of the form ``HH:MM~HH:MM``:
the window during which grid charging is allowed and the window during which
surplus may be fed back to the grid. ``00:00~00:00`` means "switched off", which
is how the vendor app shows a disabled window too.

They are exposed as text rather than time entities because the device takes the
whole range in one value: a time entity would write twice, and the first write
would land as a half-set window.
"""
from __future__ import annotations

import logging
import re

from homeassistant.components.text import TextEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import resolve_setting_key
from .const import DOMAIN
from .device import inverter_device_info

_LOGGER = logging.getLogger(__name__)

# Shape only: the field is fixed at eleven characters and the separator between
# the two ends is a tilde. Minutes are accepted by the API but the firmware acts
# on whole hours, so a value like 07:30~15:30 is stored and then read back as the
# hour boundary — that is the device's behaviour, not something to hide here.
WINDOW_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]~([01][0-9]|2[0-3]):[0-5][0-9]$"
WINDOW_RE = re.compile(WINDOW_PATTERN)

WINDOWS: tuple[dict[str, str], ...] = (
    {
        "setting_key": "acChargingTime",
        "suffix": "AC Charging Window",
        "uid": "ac_charging_window",
        "setter": "set_charging_window",
        "icon": "mdi:battery-clock",
    },
    {
        "setting_key": "batteryEnergyGridFeedingTime",
        "suffix": "Grid Feed-In Window",
        "uid": "grid_feeding_window",
        "setter": "set_grid_feeding_window",
        "icon": "mdi:transmission-tower-export",
    },
)


def is_valid_window(value: str | None) -> bool:
    """Whether ``value`` has the shape the device expects."""
    return bool(WINDOW_RE.match(value or ""))


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up the window entities for each device."""
    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    station_id: str = data["station_id"]
    device_coordinators = data["device_coordinators"]

    entities: list[TextEntity] = []
    for device_id, coordinator in device_coordinators.items():
        device_name = (coordinator.device_meta or {}).get("name") or device_id
        for window in WINDOWS:
            entities.append(
                SolarOfThingsWindowText(
                    api, coordinator, station_id, device_id, device_name, window
                )
            )

    async_add_entities(entities)


class SolarOfThingsWindowText(CoordinatorEntity, TextEntity):
    """One schedule window, read from the settings cache and written by key."""

    _attr_native_min = 11
    _attr_native_max = 11
    _attr_pattern = WINDOW_PATTERN

    def __init__(
        self,
        api,
        coordinator,
        station_id: str,
        device_id: str,
        device_name: str,
        window: dict[str, str],
    ) -> None:
        super().__init__(coordinator)
        self._api = api
        self._station_id = station_id
        self._device_id = device_id
        self._device_name = device_name
        self._setting_key = window["setting_key"]
        self._setter = window["setter"]
        self._attr_name = f"{device_name} {window['suffix']}"
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{device_id}_{window['uid']}"
        self._attr_icon = window["icon"]

    @property
    def device_info(self):
        return inverter_device_info(
            self.hass,
            self.platform.config_entry.entry_id if self.platform and self.platform.config_entry else None,
            self._station_id,
            self._device_id,
            self._device_name,
            (self.coordinator.data.get("device_meta") or {}).get("model") if self.coordinator.data else None,
        )

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        settings = (self.coordinator.data or {}).get("settings")
        return resolve_setting_key(settings, self._setting_key) is not None

    @property
    def native_value(self) -> str | None:
        settings = (self.coordinator.data or {}).get("settings") or {}
        key = resolve_setting_key(settings, self._setting_key)
        entry = settings.get(key) if key else None
        if entry is None:
            return None
        raw = entry.get("value") if isinstance(entry, dict) else entry
        return str(raw) if raw is not None else None

    async def async_set_value(self, value: str) -> None:
        if not is_valid_window(value):
            raise ValueError(f"window must look like 07:00~15:00, got {value!r}")
        settings = (self.coordinator.data or {}).get("settings")
        setter = getattr(self._api, self._setter)
        await self.hass.async_add_executor_job(setter, self._device_id, value, settings)
        await self.coordinator.async_request_refresh()
