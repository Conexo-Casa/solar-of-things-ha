"""Sensor platform for Solar of Things.

Every sensor is described by an :class:`EntitySpec` — the same object the
control platforms consume.  A spec comes from one of three places:

* the catalogue (what this firmware reports),
* ``derived_specs()`` (values the integration calculates itself),
* ``station_specs()`` (station-level summaries).

Nothing here knows an attribute key: the platform turns a spec into an entity.
"""
from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import PERCENTAGE, UnitOfEnergy
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .catalogue import (
    PLATFORM_SENSOR,
    EntitySpec,
    build_specs,
    derived_specs,
    station_specs,
)
from .const import DOMAIN
from .device import inverter_device_info

_LOGGER = logging.getLogger(__name__)

#: Keys whose historical entity id does not match the slug of their label
#: ("Battery State of Charge" would become ``battery_state_of_charge`` where the
#: entity has always been ``battery_soc``).  Renaming would orphan the recorder
#: history, so these keep a translation key.  Four entries beat a table of 22.
_NAME_STABILITY: dict[str, str] = {
    "batterySOC": "battery_soc",
    "feedInPower": "feed_in_power",
    "gridPower": "grid_power",
    "monthly_solar_percentage": "monthly_solar_percentage",
}


def _device_specs(
    catalogue: Any,
    voltage_family: int | None = None,
    supported_keys: set[str] | None = None,
) -> dict[str, EntitySpec]:
    """Sensor specs for one device: catalogue first, derived readings as fill."""
    # The six canonical readings are ours to compute and always exist; the
    # optional ones (per-string PV, feed-in) follow the capability probe.
    specs = derived_specs(supported_keys)
    if catalogue is None:
        return specs

    catalogue_specs = {
        key: spec
        for key, spec in build_specs(catalogue, voltage_family, supported_keys).items()
        if spec.platform == PLATFORM_SENSOR
    }
    merged = dict(specs)
    merged.update(catalogue_specs)      # the catalogue wins on a shared key
    return merged


async def async_setup_entry(
    hass: HomeAssistant,
    entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up Solar of Things sensors."""

    data = hass.data[DOMAIN][entry.entry_id]
    station_id: str = data["station_id"]
    device_coordinators = data["device_coordinators"]
    station_coordinator = data["station_coordinator"]

    entities: list[SensorEntity] = []
    catalogues: dict[str, Any] = data.get("catalogues") or {}
    voltage_family = data.get("voltage_family")
    supported_keys = data.get("supported_keys")

    for device_id, coordinator in device_coordinators.items():
        device_name = (coordinator.device_meta or {}).get("name") or device_id
        specs = _device_specs(
            catalogues.get(device_id), voltage_family, supported_keys
        )
        entities.extend(
            SolarOfThingsDeviceSensor(
                coordinator=coordinator,
                station_id=station_id,
                device_id=device_id,
                device_name=device_name,
                spec=spec,
            )
            for spec in specs.values()
        )

    if station_coordinator:
        entities.extend(
            SolarOfThingsStationSensor(
                coordinator=station_coordinator,
                station_id=station_id,
                spec=spec,
            )
            for spec in station_specs().values()
        )

    async_add_entities(entities)


class SolarOfThingsDeviceSensor(CoordinatorEntity, SensorEntity):
    """One reading of one device, described entirely by its spec."""

    def __init__(
        self,
        coordinator,
        station_id: str,
        device_id: str,
        device_name: str,
        spec: EntitySpec,
    ) -> None:
        super().__init__(coordinator)

        self._spec = spec
        self._station_id = station_id
        self._device_id = device_id
        self._device_name = device_name
        self._sensor_key = spec.key

        self._attr_has_entity_name = True
        # A spec that came from the catalogue carries the vendor's own label.
        self._attr_translation_key = (
            _NAME_STABILITY.get(spec.key) if spec.source in ("derived", "station") else None
        )
        if not self._attr_translation_key:
            self._attr_name = spec.name
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{device_id}_{spec.key}"
        self._attr_icon = spec.icon
        self._attr_entity_registry_enabled_default = spec.enabled_default

        unit = spec.unit
        device_class = spec.device_class
        if device_class == "enum":
            # An enum sensor must not carry a state_class; the labels come from
            # the catalogue so the value reads "Battery Mode", never a code.
            self._attr_device_class = SensorDeviceClass.ENUM
            self._attr_options = list(spec.options or ())
        elif device_class:
            try:
                self._attr_device_class = SensorDeviceClass(device_class)
            except ValueError:
                self._attr_device_class = None
            if unit:
                self._attr_native_unit_of_measurement = unit
            self._attr_state_class = (
                SensorStateClass.TOTAL_INCREASING
                if device_class == "energy"
                else SensorStateClass.MEASUREMENT
            )
        elif unit == "%":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT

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
    def native_value(self):
        if self._spec.source == "settings":
            # Config mirror: the value lives in the settings cache, never in the
            # time series.
            settings = (self.coordinator.data or {}).get("settings") or {}
            entry = settings.get(self._sensor_key)
            raw = entry.get("value") if isinstance(entry, dict) else entry
            if raw is None:
                return None
            try:
                return round(float(raw), 2)
            except (TypeError, ValueError):
                return None

        ts = (self.coordinator.data or {}).get("time_series") or {}
        val = ts.get(self._sensor_key)
        if val is None:
            return None

        choices = {value: label for value, label in self._spec.choices}
        if choices:
            # The API may send the raw value as a number or a string.
            raw = str(val).strip()
            return choices.get(raw) or choices.get(raw.removesuffix(".0")) or str(val)

        try:
            return round(float(val), 2)
        except (TypeError, ValueError):
            return str(val)


class SolarOfThingsStationSensor(CoordinatorEntity, SensorEntity):
    """Station-level summary (daily, monthly, yearly, lifetime)."""

    def __init__(self, coordinator, station_id: str, spec: EntitySpec) -> None:
        super().__init__(coordinator)

        self._spec = spec
        self._station_id = station_id
        self._sensor_key = spec.key

        self._attr_has_entity_name = True
        self._attr_translation_key = _NAME_STABILITY.get(spec.key)
        if not self._attr_translation_key:
            self._attr_name = f"Station {station_id} {spec.name}"
        self._attr_unique_id = f"{DOMAIN}_{station_id}_{spec.key}"
        self._attr_icon = spec.icon

        if spec.unit == "kWh":
            self._attr_device_class = SensorDeviceClass.ENERGY
            self._attr_native_unit_of_measurement = UnitOfEnergy.KILO_WATT_HOUR
            # Monthly keeps its historic TOTAL: changing it would rewrite
            # existing statistics.  The daily/yearly/lifetime counters only
            # grow or reset to zero, which TOTAL_INCREASING handles.
            self._attr_state_class = (
                SensorStateClass.TOTAL
                if spec.key.startswith("monthly_")
                else SensorStateClass.TOTAL_INCREASING
            )
        elif spec.unit == "%":
            self._attr_native_unit_of_measurement = PERCENTAGE
            self._attr_state_class = SensorStateClass.MEASUREMENT

    @property
    def device_info(self):
        return {
            "identifiers": {(DOMAIN, self._station_id)},
            "name": f"Solar Station {self._station_id}",
            "manufacturer": "Siseli",
            "model": "Station",
        }

    @property
    def native_value(self):
        monthly = (self.coordinator.data or {}).get("monthly") or {}
        val = monthly.get(self._sensor_key)
        if val is None:
            return None
        try:
            return round(float(val), 2)
        except (TypeError, ValueError):
            return None
