"""Regression tests for background task lifecycle and gateway child discovery."""

import asyncio
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import pytest
from pytest_homeassistant.common import MockConfigEntry

from custom_components.heiman_intelligence import climate, cover, light
from custom_components.heiman_intelligence.const import DOMAIN
from custom_components.heiman_intelligence.coordinator import (
    HeimanIntelligenceCoordinator,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
def gateway_entry(hass):
    """Create an entry with the identity used by previously configured gateways."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Heiman gateway",
        unique_id="a8c1d6000001",
        data={
            "host": "192.168.1.50",
            "device_type": "gateway",
            "mac_address": "a8c1d6000001",
        },
    )
    entry.add_to_hass(hass)
    return entry


def gateway_data(device_type, child_ids):
    """Build the protocol data for gateway children from the real model contract."""
    return {
        "info": {
            "mac": "a8c1d6000001",
            "deviceType": "gateway",
            "devices": [
                {"id": child_id, "type": device_type, "name": child_id}
                for child_id in child_ids
            ],
        },
        "state": {
            "online": True,
            "devices": [
                {"id": child_id, "online": True, "properties": {"power": True}}
                for child_id in child_ids
            ],
        },
    }


@pytest.mark.parametrize(
    ("platform", "device_type"),
    [(climate, "thermostat"), (cover, "curtain"), (light, "rgb_light")],
)
@pytest.mark.parametrize("initially_online", [False, True])
async def test_gateway_child_discovery(
    hass, gateway_entry, platform, device_type, initially_online
):
    """Recovery and later pairing add children once and preserve existing IDs."""
    snapshot = gateway_data(device_type, ["first"])
    device = SimpleNamespace(
        host="192.168.1.50",
        port=80,
        last_error="offline",
        async_get_state=AsyncMock(
            return_value=snapshot["state"] if initially_online else {}
        ),
        async_get_info=AsyncMock(return_value=snapshot["info"]),
    )
    coordinator = HeimanIntelligenceCoordinator(hass, gateway_entry, device)
    hass.data[DOMAIN] = {gateway_entry.entry_id: coordinator}
    added = []
    try:
        await coordinator.async_startup_refresh()
        await platform.async_setup_entry(hass, gateway_entry, added.extend)
        assert len(added) == int(initially_online)

        # The first successful poll must create children after an offline setup.
        device.async_get_state.return_value = snapshot["state"]
        await coordinator.async_refresh()
        assert [entity.unique_id for entity in added] == [
            f"a8c1d6000001_first_{platform.__name__.rsplit('.', 1)[-1]}"
        ]
        first = added[0]

        snapshot = gateway_data(device_type, ["first", "second"])
        device.async_get_state.return_value = snapshot["state"]
        device.async_get_info.return_value = snapshot["info"]
        await coordinator.async_refresh()
        assert len(added) == 2
        assert added[0] is first
        assert len({entity.unique_id for entity in added}) == 2

        # Polls and websocket state updates must not create duplicate entities.
        await coordinator.async_refresh()
        await coordinator._async_handle_event_message(
            '{"type":"device_update","ha_state":{"id":"first","properties":{"power":false}}}'
        )
        assert len(added) == 2

        # A child disappearing and returning keeps its original entity.
        coordinator.async_set_updated_data(gateway_data(device_type, []))
        coordinator.async_set_updated_data(deepcopy(snapshot))
        assert len(added) == 2

        await gateway_entry._async_process_on_unload(hass)
        assert not coordinator._listeners
        coordinator.async_set_updated_data(
            gateway_data(device_type, ["first", "second", "third"])
        )
        assert len(added) == 2
    finally:
        await gateway_entry._async_process_on_unload(hass)


async def test_background_loops_do_not_block_startup_and_stop_on_unload(
    hass,
    gateway_entry,
    enable_custom_integrations,
):
    """The normal entry setup and unload manage both infinite background loops."""

    class WebSocket:
        def __init__(self):
            self.send_json = AsyncMock()
            self.close = AsyncMock()

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.Event().wait()
            raise StopAsyncIteration

    websocket = WebSocket()
    device = SimpleNamespace(
        host="192.168.1.50",
        port=80,
        last_error="offline",
        async_get_state=AsyncMock(return_value={}),
        async_get_info=AsyncMock(return_value={}),
        async_ws_connect=AsyncMock(return_value=websocket),
        close=AsyncMock(),
    )
    with (
        patch("homeassistant.components.zeroconf.async_setup", return_value=True),
        patch(
            "custom_components.heiman_intelligence.api.HeimanIntelligenceDevice",
            return_value=device,
        ),
        patch.object(
            hass.config_entries, "async_forward_entry_setups", return_value=None
        ),
        patch.object(hass.config_entries, "async_unload_platforms", return_value=True),
    ):
        assert await hass.config_entries.async_setup(gateway_entry.entry_id)
        coordinator = gateway_entry.runtime_data
        tasks = (coordinator._event_task, coordinator._reconnect_task)
        try:
            assert all(task is not None and not task.done() for task in tasks)
            assert set(tasks) <= gateway_entry._background_tasks
            await asyncio.wait_for(hass.async_block_till_done(), timeout=1)
            assert all(not task.done() for task in tasks)

            coordinator.async_start_events()
            coordinator.async_start_reconnect()
            assert tasks == (coordinator._event_task, coordinator._reconnect_task)
        finally:
            assert await hass.config_entries.async_unload(gateway_entry.entry_id)
        assert all(task.cancelled() for task in tasks)
        assert not gateway_entry._background_tasks
        websocket.close.assert_awaited_once()
        device.close.assert_awaited_once()
