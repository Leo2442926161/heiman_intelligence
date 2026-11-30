"""Regression coverage for service authorization and command failure reporting."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from homeassistant.auth.const import GROUP_ID_USER
from homeassistant.core import Context
from homeassistant.exceptions import HomeAssistantError, Unauthorized

from custom_components.heiman_intelligence import async_setup, async_unload_entry
from custom_components.heiman_intelligence.climate import (
    HeimanIntelligenceClimate,
    HVACMode,
)
from custom_components.heiman_intelligence.const import DOMAIN
from custom_components.heiman_intelligence.cover import HeimanIntelligenceCover
from custom_components.heiman_intelligence.light import HeimanIntelligenceLight

pytestmark = pytest.mark.asyncio

SERVICES = [
    ("set_property", {"property": "power", "value": True}),
    (
        "call_action",
        {"action": "reset", "device_id": "child", "params": {"test": True}},
    ),
    (
        "install_firmware",
        {"url": "http://firmware.invalid/image.bin", "version": "2.0"},
    ),
]


@pytest.fixture
def coordinator():
    """Supply device responses without making network calls."""
    return SimpleNamespace(
        device=SimpleNamespace(
            host="192.168.1.50",
            last_error="Device rejected request",
            async_set_state=AsyncMock(return_value=True),
            async_call_action=AsyncMock(return_value=True),
            close=AsyncMock(),
        ),
        async_request_refresh=AsyncMock(),
        async_shutdown=AsyncMock(),
    )


@pytest.mark.parametrize(("service", "data"), SERVICES)
async def test_service_authorization(hass, hass_admin_user, coordinator, service, data):
    """An ordinary user cannot reach the device through any advanced service."""
    await async_setup(hass, {})
    hass.data[DOMAIN]["entry"] = coordinator
    user = await hass.auth.async_create_user("ordinary", group_ids=[GROUP_ID_USER])
    with pytest.raises(Unauthorized):
        await hass.services.async_call(
            DOMAIN,
            service,
            {"entry_id": "entry", **data},
            blocking=True,
            context=Context(user_id=user.id),
        )
    coordinator.device.async_set_state.assert_not_awaited()
    coordinator.device.async_call_action.assert_not_awaited()

    await hass.services.async_call(
        DOMAIN,
        service,
        {"entry_id": "entry", **data},
        blocking=True,
        context=Context(user_id=hass_admin_user.id),
    )
    coordinator.async_request_refresh.assert_awaited_once()
    if service == "set_property":
        coordinator.device.async_set_state.assert_awaited_once_with(
            hass, "power", True, None
        )
    elif service == "call_action":
        coordinator.device.async_call_action.assert_awaited_once_with(
            hass, "reset", "child", {"test": True}
        )
    else:
        coordinator.device.async_call_action.assert_awaited_once_with(
            hass,
            "ota_update",
            None,
            {"url": "http://firmware.invalid/image.bin", "version": "2.0"},
        )


@pytest.mark.parametrize(("service", "data"), SERVICES)
async def test_service_rejected_command(hass, coordinator, service, data):
    """Device failures reach callers as HomeAssistantError."""
    await async_setup(hass, {})
    hass.data[DOMAIN]["entry"] = coordinator
    coordinator.device.async_set_state.return_value = False
    coordinator.device.async_call_action.return_value = False
    with pytest.raises(HomeAssistantError, match="Device rejected request"):
        await hass.services.async_call(
            DOMAIN, service, {"entry_id": "entry", **data}, blocking=True
        )
    coordinator.async_request_refresh.assert_not_awaited()


@pytest.mark.parametrize(("service", "data"), SERVICES)
@pytest.mark.parametrize("unload", [False, True])
async def test_service_missing_entry(hass, coordinator, service, data, unload):
    """A missing entry is handled before and after the last entry unloads."""
    await async_setup(hass, {})
    if unload:
        hass.data[DOMAIN]["entry"] = coordinator
        hass.config_entries.async_unload_platforms = AsyncMock(return_value=True)
        entry = SimpleNamespace(entry_id="entry", runtime_data=coordinator)
        assert await async_unload_entry(hass, entry)
        assert DOMAIN not in hass.data
    with pytest.raises(HomeAssistantError, match="No Heiman Intelligence config entry"):
        await hass.services.async_call(
            DOMAIN, service, {"entry_id": "entry", **data}, blocking=True
        )


COMMANDS = [
    (
        HeimanIntelligenceClimate,
        "async_set_hvac_mode",
        {"hvac_mode": HVACMode.HEAT},
        "heating",
        True,
    ),
    (
        HeimanIntelligenceClimate,
        "async_set_temperature",
        {"temperature": 22},
        "target_temperature",
        22,
    ),
    (HeimanIntelligenceCover, "async_open_cover", {}, "position", 100),
    (HeimanIntelligenceCover, "async_close_cover", {}, "position", 0),
    (
        HeimanIntelligenceCover,
        "async_set_cover_position",
        {"position": 35},
        "position",
        35,
    ),
    (HeimanIntelligenceCover, "async_stop_cover", {}, "stop", True),
    (HeimanIntelligenceLight, "async_turn_on", {}, "power", True),
    (HeimanIntelligenceLight, "async_turn_off", {}, "power", False),
]


def entity_for(entity_class, hass, coordinator):
    """Use real entity command methods with a gateway child endpoint."""
    entity = object.__new__(entity_class)
    entity.hass = hass
    entity.coordinator = coordinator
    entity._endpoint = SimpleNamespace(id="child", control_ids=("child",), raw={})
    if entity_class is HeimanIntelligenceLight:
        entity._first_key = lambda keys, default: default
    return entity


@pytest.mark.parametrize(
    ("entity_class", "method", "kwargs", "property_id", "value"), COMMANDS
)
@pytest.mark.parametrize("success", [True, False])
async def test_entity_commands(
    hass, coordinator, entity_class, method, kwargs, property_id, value, success
):
    """All affected entity commands preserve payloads and expose rejected writes."""
    entity = entity_for(entity_class, hass, coordinator)
    coordinator.device.async_set_state.return_value = success
    if success:
        await getattr(entity, method)(**kwargs)
        coordinator.async_request_refresh.assert_awaited_once()
    else:
        with pytest.raises(HomeAssistantError, match="Device rejected request"):
            await getattr(entity, method)(**kwargs)
    coordinator.device.async_set_state.assert_awaited_once_with(
        hass, property_id, value, ("child",)
    )


@pytest.mark.parametrize("failed_index", [None, 0, 1, 2, 3])
async def test_light_multiple_properties(hass, coordinator, failed_index):
    """Stop at the failed attribute and refresh the state of completed writes."""
    entity = entity_for(HeimanIntelligenceLight, hass, coordinator)
    results = [True] * 4
    if failed_index is not None:
        results[failed_index] = False
    coordinator.device.async_set_state.side_effect = results
    kwargs = {"brightness": 128, "color_temp_kelvin": 3000, "rgb_color": (1, 2, 3)}
    if failed_index is None:
        await entity.async_turn_on(**kwargs)
        assert coordinator.device.async_set_state.await_count == 4
        assert coordinator.device.async_set_state.await_args.args == (
            hass,
            "rgb",
            [1, 2, 3],
            ("child",),
        )
    else:
        with pytest.raises(HomeAssistantError, match="Device rejected request"):
            await entity.async_turn_on(**kwargs)
        assert coordinator.device.async_set_state.await_count == failed_index + 1
    coordinator.async_request_refresh.assert_awaited_once()


async def test_zeroconf_setup_and_address_change(hass, enable_custom_integrations):
    """Discovery still confirms devices and updates existing addresses by MAC."""
    from unittest.mock import patch

    from homeassistant.config_entries import SOURCE_ZEROCONF
    from homeassistant.data_entry_flow import FlowResultType

    info = {"mac": "A8:C1:D6:00:00:01", "name": "Heiman test", "model": "test"}
    with (
        patch("homeassistant.components.zeroconf.async_setup", return_value=True),
        patch(
            "custom_components.heiman_intelligence.config_flow.HeimanIntelligenceConfigFlow._async_get_info",
            return_value=info,
        ),
        patch(
            "custom_components.heiman_intelligence.async_setup_entry", return_value=True
        ),
    ):
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data={"host": "192.168.1.50", "port": 8088},
        )
        assert result["type"] is FlowResultType.FORM
        assert result["step_id"] == "confirm"
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
        assert result["type"] is FlowResultType.CREATE_ENTRY
        entry = result["result"]
        assert entry.unique_id == "a8c1d6000001"
        await hass.async_block_till_done()
        result = await hass.config_entries.flow.async_init(
            DOMAIN,
            context={"source": SOURCE_ZEROCONF},
            data={"host": "192.168.1.60", "port": 80},
        )
        assert result["type"] is FlowResultType.ABORT
        assert result["reason"] == "already_configured"
        assert entry.data["host"] == "192.168.1.60"
        assert entry.data["port"] == 80
        assert len(hass.config_entries.async_entries(DOMAIN)) == 1
        await hass.async_block_till_done()


@pytest.mark.parametrize("response", [{"ok": True}, {"ok": False, "error": "rejected"}])
@pytest.mark.usefixtures("socket_enabled")
async def test_service_http_response(hass, aiohttp_server, coordinator, response):
    """Pass real HTTP device responses through the normal HA service entry point."""
    from aiohttp import web

    from custom_components.heiman_intelligence.api import HeimanIntelligenceDevice

    payloads = []

    async def control(request):
        payloads.append(await request.json())
        return web.json_response(response)

    app = web.Application()
    app.router.add_post("/control", control)
    server = await aiohttp_server(app)
    device = HeimanIntelligenceDevice(server.host, server.port)
    coordinator.device = device
    await async_setup(hass, {})
    hass.data[DOMAIN]["entry"] = coordinator
    try:
        call = hass.services.async_call(
            DOMAIN,
            "set_property",
            {
                "entry_id": "entry",
                "device_id": "child",
                "property": "power",
                "value": True,
            },
            blocking=True,
        )
        if response["ok"]:
            await call
            coordinator.async_request_refresh.assert_awaited_once()
        else:
            with pytest.raises(HomeAssistantError, match="rejected"):
                await call
            coordinator.async_request_refresh.assert_not_awaited()
        assert payloads == [{"device_id": "child", "property": "power", "value": True}]
    finally:
        await device.close()


@pytest.mark.parametrize(
    "error", [TimeoutError("timed out"), ConnectionError("offline")]
)
async def test_service_unreachable_device(hass, coordinator, error):
    """Transport failures become visible service errors through the device API."""
    from unittest.mock import patch

    import aiohttp

    from custom_components.heiman_intelligence.api import HeimanIntelligenceDevice

    device = HeimanIntelligenceDevice("192.168.1.50")
    coordinator.device = device
    await async_setup(hass, {})
    hass.data[DOMAIN]["entry"] = coordinator
    transport_error = (
        aiohttp.ClientConnectionError(str(error))
        if isinstance(error, ConnectionError)
        else error
    )
    try:
        with patch("aiohttp.ClientSession.post", side_effect=transport_error):
            with pytest.raises(HomeAssistantError, match=str(error)):
                await hass.services.async_call(
                    DOMAIN,
                    "set_property",
                    {"entry_id": "entry", "property": "power", "value": True},
                    blocking=True,
                )
        coordinator.async_request_refresh.assert_not_awaited()
    finally:
        await device.close()
