"""Switch platform for Solar of Things integration."""
from __future__ import annotations

import logging

from homeassistant.components.switch import SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import resolve_setting_key
from .device import inverter_device_info
from .catalogue import PLATFORM_SWITCH, build_specs, unique_suffix
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    station_id: str = data["station_id"]
    device_coordinators = data["device_coordinators"]

    entities: list[SwitchEntity] = []
    catalogues = data.get("catalogues") or {}
    voltage_family = data.get("voltage_family")

    for device_id, coordinator in device_coordinators.items():
        device_name = (coordinator.device_meta or {}).get("name") or device_id
        catalogue = catalogues.get(device_id)
        specs = [
            spec
            for spec in build_specs(catalogue, voltage_family).values()
            if spec.platform == PLATFORM_SWITCH
        ] if catalogue else []

        entities.extend(
            SolarOfThingsCatalogueSwitch(
                api, coordinator, station_id, device_id, device_name, spec
            )
            for spec in specs
        )

    async_add_entities(entities)


class _BaseSwitch(CoordinatorEntity, SwitchEntity):
    # Canonical setting key this entity controls (set by subclasses). See
    # resolve_setting_key() in api.py: lets a firmware that exposes this
    # control under a different key name still work, and a firmware that
    # doesn't expose it under any known name report unavailable instead of
    # offering a control guaranteed to fail.
    _canonical_key: str = ""

    def __init__(self, api, coordinator, station_id: str, device_id: str, device_name: str) -> None:
        super().__init__(coordinator)
        self._api = api
        self._station_id = station_id
        self._device_id = device_id
        self._device_name = device_name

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
        return resolve_setting_key(settings, self._canonical_key) is not None


class SolarOfThingsCatalogueSwitch(_BaseSwitch):
    """A two-state setting (Off/On) described by the catalogue."""

    def __init__(
        self,
        api,
        coordinator,
        station_id: str,
        device_id: str,
        device_name: str,
        spec,
    ) -> None:
        super().__init__(api, coordinator, station_id, device_id, device_name)
        self._spec = spec
        self._canonical_key = spec.key
        self._attr_name = spec.name
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{device_id}_{unique_suffix(spec.key)}"
        # ("0", "Off"), ("1", "On") on every firmware seen so far; take the
        # values from the catalogue rather than hardcoding them.
        self._off_value = spec.choices[0][0] if spec.choices else "0"
        self._on_value = spec.choices[1][0] if len(spec.choices) > 1 else "1"

    def _raw_value(self) -> str | None:
        settings = (self.coordinator.data or {}).get("settings") or {}
        key = resolve_setting_key(settings, self._canonical_key)
        entry = settings.get(key) if key else None
        raw = entry.get("value") if isinstance(entry, dict) else entry
        return None if raw is None else str(raw)

    @property
    def is_on(self) -> bool | None:
        raw = self._raw_value()
        if raw is None:
            return None
        return raw == self._on_value

    async def async_turn_on(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(
            self._api._write_setting, self._device_id, self._canonical_key, self._on_value
        )
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs) -> None:
        await self.hass.async_add_executor_job(
            self._api._write_setting, self._device_id, self._canonical_key, self._off_value
        )
        await self.coordinator.async_request_refresh()
