from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.components.climate import (
    ClimateEntity,
    ClimateEntityFeature,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN, UNIT_CELSIUS
from .coordinator import HeimanIntelligenceCoordinator
from .model import (
    HeimanEndpoint,
    climate_endpoints,
    endpoint_available,
    endpoint_device_info,
    get_property_value,
    normalize_identifier,
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: config_entries.ConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator: HeimanIntelligenceCoordinator = hass.data[DOMAIN][entry.entry_id]
    known_unique_ids: set[str] = set()

    def add_new_entities() -> None:
        entities: list[HeimanIntelligenceClimate] = []
        for endpoint in climate_endpoints(coordinator.data, entry):
            unique_id = HeimanIntelligenceClimate.make_unique_id(entry, endpoint)
            if unique_id in known_unique_ids:
                continue
            known_unique_ids.add(unique_id)
            entities.append(
                HeimanIntelligenceClimate(
                    coordinator=coordinator, entry=entry, endpoint=endpoint
                )
            )
        if entities:
            async_add_entities(entities)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class HeimanIntelligenceClimate(CoordinatorEntity[HeimanIntelligenceCoordinator], ClimateEntity):
    _attr_has_entity_name = True
    _attr_temperature_unit = UNIT_CELSIUS
    _attr_hvac_modes = [HVACMode.OFF, HVACMode.HEAT]
    _attr_supported_features = ClimateEntityFeature.TARGET_TEMPERATURE
    _attr_target_temperature_step = 1.0
    _attr_min_temp = 5.0
    _attr_max_temp = 35.0

    @staticmethod
    def make_unique_id(
        entry: config_entries.ConfigEntry, endpoint: HeimanEndpoint
    ) -> str:
        root = normalize_identifier(entry.unique_id or entry.entry_id)
        return f"{root}_{endpoint.id}_climate"

    def __init__(
        self,
        coordinator: HeimanIntelligenceCoordinator,
        entry: config_entries.ConfigEntry,
        endpoint: HeimanEndpoint,
    ) -> None:
        super().__init__(coordinator)
        self._endpoint = endpoint
        self._attr_unique_id = self.make_unique_id(entry, endpoint)
        self._attr_name = endpoint.name
        self._attr_device_info = endpoint_device_info(endpoint, entry)

    @property
    def current_temperature(self) -> float | None:
        value = get_property_value(self.coordinator.data, self._endpoint.id, "temperature")
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @property
    def target_temperature(self) -> float | None:
        value = get_property_value(
            self.coordinator.data, self._endpoint.id, "target_temperature"
        )
        try:
            return float(value)
        except (TypeError, ValueError):
            return None

    @property
    def hvac_mode(self) -> HVACMode:
        mode = get_property_value(self.coordinator.data, self._endpoint.id, "hvac_mode")
        if isinstance(mode, str) and mode.lower() == HVACMode.HEAT:
            return HVACMode.HEAT
        heating = get_property_value(self.coordinator.data, self._endpoint.id, "heating")
        return HVACMode.HEAT if heating else HVACMode.OFF

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._async_set_property("heating", hvac_mode == HVACMode.HEAT)

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if temperature is None:
            return
        await self._async_set_property("target_temperature", temperature)

    async def _async_set_property(self, property_id: str, value: Any) -> None:
        ok = await self.coordinator.device.async_set_state(
            self.hass, property_id, value, self._endpoint.control_ids
        )
        if not ok:
            message = f"Failed to set {property_id} on {self._endpoint.id}"
            if detail := self.coordinator.device.last_error:
                message = f"{message}: {detail}"
            raise HomeAssistantError(message)
        await self.coordinator.async_request_refresh()

    @property
    def available(self) -> bool:
        return endpoint_available(
            self.coordinator.data,
            self._endpoint.id,
            self.coordinator.last_update_success,
        )
