"""Select platform for Solar of Things integration."""
from __future__ import annotations

import logging

from homeassistant.components.select import SelectEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .api import resolve_setting_key
from .device import inverter_device_info
from .catalogue import PLATFORM_SELECT, build_specs, unique_suffix
from .const import DOMAIN

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(hass: HomeAssistant, entry: ConfigEntry, async_add_entities: AddEntitiesCallback) -> None:
    data = hass.data[DOMAIN][entry.entry_id]
    api = data["api"]
    station_id: str = data["station_id"]
    device_coordinators = data["device_coordinators"]

    entities: list[SelectEntity] = []
    catalogues = data.get("catalogues") or {}
    voltage_family = data.get("voltage_family")

    for device_id, coordinator in device_coordinators.items():
        device_name = (coordinator.device_meta or {}).get("name") or device_id
        catalogue = catalogues.get(device_id)
        specs = [
            spec
            for spec in build_specs(catalogue, voltage_family).values()
            if spec.platform == PLATFORM_SELECT
        ] if catalogue else []

        entities.extend(
            SolarOfThingsCatalogueSelect(
                api, coordinator, station_id, device_id, device_name, spec
            )
            for spec in specs
        )

    async_add_entities(entities)


class _BaseSelect(CoordinatorEntity, SelectEntity):
    # Canonical setting key this entity controls (set by subclasses). Used
    # with resolve_setting_key() so a firmware that exposes the same control
    # under a different key name (#18) still reads and writes correctly, and
    # a firmware that doesn't expose it under any known name reports
    # unavailable instead of offering a control guaranteed to fail.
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


class SolarOfThingsCatalogueSelect(_BaseSelect):
    """An enum setting whose values and labels came from the catalogue."""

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
        self._attr_options = [label for _value, label in spec.choices]

    def _raw_value(self) -> str | None:
        settings = (self.coordinator.data or {}).get("settings") or {}
        key = resolve_setting_key(settings, self._canonical_key)
        entry = settings.get(key) if key else None
        raw = entry.get("value") if isinstance(entry, dict) else entry
        return None if raw is None else str(raw)

    @property
    def current_option(self) -> str | None:
        raw = self._raw_value()
        for value, label in self._spec.choices:
            if value == raw:
                return label
        return None

    async def async_select_option(self, option: str) -> None:
        for value, label in self._spec.choices:
            if label == option:
                await self.hass.async_add_executor_job(
                    self._api._write_setting, self._device_id, self._canonical_key, value
                )
                await self.coordinator.async_request_refresh()
                return
        raise ValueError(f"{option!r} is not a valid option for {self.entity_id}")
