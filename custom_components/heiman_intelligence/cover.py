from __future__ import annotations

from typing import Any

from homeassistant import config_entries
from homeassistant.components.cover import (
    CoverDeviceClass,
    CoverEntity,
    CoverEntityFeature,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import HeimanIntelligenceCoordinator
from .model import (
    HeimanEndpoint,
    cover_endpoints,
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
        entities: list[HeimanIntelligenceCover] = []
        for endpoint in cover_endpoints(coordinator.data, entry):
            unique_id = HeimanIntelligenceCover.make_unique_id(entry, endpoint)
            if unique_id in known_unique_ids:
                continue
            known_unique_ids.add(unique_id)
            entities.append(
                HeimanIntelligenceCover(
                    coordinator=coordinator, entry=entry, endpoint=endpoint
                )
            )
        if entities:
            async_add_entities(entities)

    add_new_entities()
    entry.async_on_unload(coordinator.async_add_listener(add_new_entities))


class HeimanIntelligenceCover(CoordinatorEntity[HeimanIntelligenceCoordinator], CoverEntity):
    _attr_has_entity_name = True
    _attr_device_class = CoverDeviceClass.CURTAIN
    _attr_supported_features = (
        CoverEntityFeature.OPEN
        | CoverEntityFeature.CLOSE
        | CoverEntityFeature.STOP
        | CoverEntityFeature.SET_POSITION
    )

    @staticmethod
    def make_unique_id(
        entry: config_entries.ConfigEntry, endpoint: HeimanEndpoint
    ) -> str:
        root = normalize_identifier(entry.unique_id or entry.entry_id)
        return f"{root}_{endpoint.id}_cover"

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
    def is_closed(self) -> bool | None:
        pos = self.current_cover_position
        if pos is not None:
            return pos == 0
        return None

    @property
    def current_cover_position(self) -> int | None:
        value = get_property_value(self.coordinator.data, self._endpoint.id, "position")
        try:
            return int(value)
        except (TypeError, ValueError):
            return None

    async def async_open_cover(self, **kwargs: Any) -> None:
        await self._async_set_property("position", 100)

    async def async_close_cover(self, **kwargs: Any) -> None:
        await self._async_set_property("position", 0)

    async def async_set_cover_position(self, **kwargs: Any) -> None:
        position = kwargs.get("position")
        if position is None:
            return
        await self._async_set_property("position", position)

    async def async_stop_cover(self, **kwargs: Any) -> None:
        await self._async_set_property("stop", True)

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
