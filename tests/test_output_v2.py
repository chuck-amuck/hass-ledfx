"""Tests for the global brightness number and the area Output switches (LedFx 2.x)."""

# pylint: disable=no-member,protected-access

from __future__ import annotations

import json
from unittest.mock import AsyncMock, patch

import pytest
from homeassistant.components.number import ATTR_VALUE, SERVICE_SET_VALUE
from homeassistant.components.number import DOMAIN as NUMBER_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    SERVICE_TURN_ON,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.httpx_client import get_async_client
from httpx import Request
from pytest_homeassistant_custom_component.common import (
    load_fixture,
    mock_restore_cache,
)
from pytest_httpx import HTTPXMock

from custom_components.ledfx.client import LedFxClient
from custom_components.ledfx.const import DOMAIN, UPDATER
from custom_components.ledfx.enum import Method
from custom_components.ledfx.exceptions import LedFxRequestError
from custom_components.ledfx.updater import LedFxUpdater
from tests.setup import MOCK_IP_ADDRESS, MOCK_PORT, async_mock_client_2, async_setup, get_url

BRIGHTNESS = "number.ledfx_brightness"
OUTPUT = "switch.ledfx_wled_output"
OUTPUT_2 = "switch.ledfx_wled_1_output"


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    """Enable custom integrations"""

    yield


def _fixture(name: str) -> dict:
    return json.loads(load_fixture(name))


async def _setup(hass: HomeAssistant) -> LedFxUpdater:
    _, config_entry = await async_setup(hass)

    assert await hass.config_entries.async_setup(config_entry.entry_id)
    await hass.async_block_till_done()

    return hass.data[DOMAIN][config_entry.entry_id][UPDATER]


def _mock_config(mock_client, brightness: float | None) -> None:
    config: dict = _fixture("config_v2_data.json")

    if brightness is not None:
        config["global_brightness"] = brightness

    mock_client.return_value.config = AsyncMock(return_value=config)


def _mock_virtuals(
    mock_client,
    preview_only: dict[str, bool],
    slices: dict[str, float] | None = None,
) -> None:
    """Mock virtuals; `slices` makes virtuals slices (is_device false) with that max_brightness."""

    virtuals: dict = _fixture("virtuals_data.json")

    for code, value in preview_only.items():
        virtuals["virtuals"][code]["config"]["preview_only"] = value

    for code, brightness in (slices or {}).items():
        virtuals["virtuals"][code]["is_device"] = False
        virtuals["virtuals"][code]["config"]["max_brightness"] = brightness

    mock_client.return_value.virtuals = AsyncMock(return_value=virtuals)


@pytest.mark.asyncio
async def test_client_updates(hass: HomeAssistant, httpx_mock: HTTPXMock) -> None:
    """Config and virtual updates send only the changed keys."""

    success: str = json.dumps({"status": "success"})
    httpx_mock.add_response(text=success, method=Method.PUT, is_reusable=True)
    httpx_mock.add_response(text=success, method=Method.POST)

    client = LedFxClient(get_async_client(hass, False), MOCK_IP_ADDRESS, MOCK_PORT)

    await client.update_config({"global_brightness": 0.4})
    await client.update_virtual_config("wled", {"preview_only": True})
    await client.force_color("wled", "#000000")

    requests: list[Request] = httpx_mock.get_requests(method=Method.PUT)
    assert requests[0].url == get_url("config")
    assert json.loads(requests[0].content) == {"global_brightness": 0.4}

    request: Request | None = httpx_mock.get_request(method=Method.POST)
    assert request is not None
    assert request.url == get_url("virtuals")
    assert json.loads(request.content) == {
        "id": "wled",
        "config": {"preview_only": True},
    }

    assert requests[-1].url == get_url("virtuals_tools/wled")
    assert json.loads(requests[-1].content) == {
        "tool": "force_color",
        "color": "#000000",
    }


@pytest.mark.asyncio
async def test_brightness(hass: HomeAssistant) -> None:
    """The number shows global_brightness as a percentage and sets it."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_config(mock_client, 0.11)
        update = mock_client.return_value.update_config = AsyncMock(
            return_value={"status": "success"}
        )

        updater = await _setup(hass)

        state = hass.states.get(BRIGHTNESS)
        assert state is not None
        assert float(state.state) == 11
        assert state.attributes["min"] == 0
        assert state.attributes["max"] == 100
        assert state.attributes["unit_of_measurement"] == "%"

        await hass.services.async_call(
            NUMBER_DOMAIN,
            SERVICE_SET_VALUE,
            {ATTR_ENTITY_ID: BRIGHTNESS, ATTR_VALUE: 40},
            blocking=True,
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with({"global_brightness": 0.4})
        assert float(hass.states.get(BRIGHTNESS).state) == 40
        assert updater.data["global_brightness"] == 0.4

        update.side_effect = LedFxRequestError("Request error")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                NUMBER_DOMAIN,
                SERVICE_SET_VALUE,
                {ATTR_ENTITY_ID: BRIGHTNESS, ATTR_VALUE: 70},
                blocking=True,
            )
        assert float(hass.states.get(BRIGHTNESS).state) == 40


@pytest.mark.asyncio
async def test_no_brightness(hass: HomeAssistant) -> None:
    """LedFx without global_brightness in its config gets no number."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)

        await _setup(hass)

        assert hass.states.get(BRIGHTNESS) is None


@pytest.mark.asyncio
async def test_output(hass: HomeAssistant) -> None:
    """A whole-device virtual's Output switch is the inverse of preview_only."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(mock_client, {"wled": False, "wled-1": True})
        update = mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )
        blank = mock_client.return_value.force_color = AsyncMock(
            return_value={"status": "success"}
        )

        await _setup(hass)

        assert hass.states.get(OUTPUT).state == STATE_ON
        assert hass.states.get(OUTPUT_2).state == STATE_OFF

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with("wled", {"preview_only": True})
        # Off also blanks the area, so a shared device doesn't keep its last frame.
        blank.assert_awaited_once_with("wled", "#000000")
        assert hass.states.get(OUTPUT).state == STATE_OFF

        update.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT_2}, blocking=True
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with("wled-1", {"preview_only": False})
        blank.assert_awaited_once()
        assert hass.states.get(OUTPUT_2).state == STATE_ON

        update.side_effect = LedFxRequestError("Request error")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_ON,
                {ATTR_ENTITY_ID: OUTPUT},
                blocking=True,
            )
        assert hass.states.get(OUTPUT).state == STATE_OFF


@pytest.mark.asyncio
async def test_output_slice(hass: HomeAssistant) -> None:
    """A slice of a shared device keeps sending: Output switches max_brightness."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(
            mock_client, {"wled": False, "wled-1": False}, {"wled": 0.6, "wled-1": 0}
        )
        update = mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )
        blank = mock_client.return_value.force_color = AsyncMock(
            return_value={"status": "success"}
        )

        await _setup(hass)

        assert hass.states.get(OUTPUT).state == STATE_ON
        # A slice at max_brightness 0 is off even though it isn't preview_only.
        assert hass.states.get(OUTPUT_2).state == STATE_OFF

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with(
            "wled", {"preview_only": False, "max_brightness": 0}
        )
        blank.assert_not_awaited()
        assert hass.states.get(OUTPUT).state == STATE_OFF

        # On again restores the brightness it had before it was turned off.
        update.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with(
            "wled", {"preview_only": False, "max_brightness": 0.6}
        )
        assert hass.states.get(OUTPUT).state == STATE_ON

        # A slice already at 0 has no remembered brightness: it gets full.
        update.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT_2}, blocking=True
        )
        await hass.async_block_till_done()

        update.assert_awaited_once_with(
            "wled-1", {"preview_only": False, "max_brightness": 1.0}
        )
        assert hass.states.get(OUTPUT_2).state == STATE_ON

        # The slice's remembered brightness is shown on the switch.
        assert hass.states.get(OUTPUT).attributes["on_max_brightness"] == 0.6


@pytest.mark.asyncio
async def test_output_slice_keeps_its_brightness(hass: HomeAssistant) -> None:
    """On leaves a slice above 0 at its own brightness, preview_only or not."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(
            mock_client, {"wled": False, "wled-1": True}, {"wled": 0.5, "wled-1": 0.5}
        )
        update = mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )

        updater = await _setup(hass)

        # Already on at 0.5: on changes nothing about its brightness.
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        update.assert_awaited_once_with("wled", {"preview_only": False})

        # preview_only with 0.5: on clears preview_only and keeps 0.5.
        update.reset_mock()
        assert hass.states.get(OUTPUT_2).state == STATE_OFF
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT_2}, blocking=True
        )
        update.assert_awaited_once_with("wled-1", {"preview_only": False})
        assert hass.states.get(OUTPUT_2).state == STATE_ON
        assert updater.data["wled-1_config"]["preview_only"] is False

        # Brightness changed in LedFx to 0.3, then off and on: 0.3 comes back.
        _mock_virtuals(mock_client, {"wled": False}, {"wled": 0.3})
        await updater.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(OUTPUT).attributes["on_max_brightness"] == 0.3

        update.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        assert updater.data["wled_config"]["max_brightness"] == 0

        # A poll that sees 0 keeps it off and keeps the remembered value.
        _mock_virtuals(mock_client, {"wled": False}, {"wled": 0})
        await updater.async_refresh()
        await hass.async_block_till_done()
        assert hass.states.get(OUTPUT).state == STATE_OFF
        assert hass.states.get(OUTPUT).attributes["on_max_brightness"] == 0.3

        update.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        update.assert_awaited_once_with(
            "wled", {"preview_only": False, "max_brightness": 0.3}
        )


@pytest.mark.asyncio
async def test_output_slice_restores_brightness(hass: HomeAssistant) -> None:
    """A slice that was off over a restart gets its remembered brightness back."""

    mock_restore_cache(hass, [State(OUTPUT, STATE_OFF, {"on_max_brightness": 0.4})])

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(mock_client, {"wled": False}, {"wled": 0})
        update = mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )

        await _setup(hass)

        assert hass.states.get(OUTPUT).attributes["on_max_brightness"] == 0.4

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        update.assert_awaited_once_with(
            "wled", {"preview_only": False, "max_brightness": 0.4}
        )


@pytest.mark.asyncio
async def test_output_removed_virtual(hass: HomeAssistant) -> None:
    """A virtual removed in LedFx leaves its Output switch unavailable."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(mock_client, {"wled": False, "wled-1": False})

        updater = await _setup(hass)
        assert hass.states.get(OUTPUT_2).state == STATE_ON

        virtuals: dict = _fixture("virtuals_data.json")
        del virtuals["virtuals"]["wled-1"]
        mock_client.return_value.virtuals = AsyncMock(return_value=virtuals)

        await updater.async_refresh()
        await hass.async_block_till_done()

        assert hass.states.get(OUTPUT_2).state == STATE_UNAVAILABLE
        assert hass.states.get(OUTPUT).state == STATE_ON


@pytest.mark.asyncio
async def test_output_blank_fails(hass: HomeAssistant) -> None:
    """A failed blank after off still leaves the whole-device switch off."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_virtuals(mock_client, {"wled": False})
        mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )
        mock_client.return_value.force_color = AsyncMock(
            side_effect=LedFxRequestError("Request error")
        )

        await _setup(hass)

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )

        assert hass.states.get(OUTPUT).state == STATE_OFF


@pytest.mark.asyncio
async def test_output_older_ledfx(hass: HomeAssistant) -> None:
    """No is_device means a whole device; no preview_only means no switch."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)

        virtuals: dict = _fixture("virtuals_data.json")
        del virtuals["virtuals"]["wled"]["is_device"]
        del virtuals["virtuals"]["wled-1"]["config"]["preview_only"]
        mock_client.return_value.virtuals = AsyncMock(return_value=virtuals)
        update = mock_client.return_value.update_virtual_config = AsyncMock(
            return_value={"status": "success"}
        )
        mock_client.return_value.force_color = AsyncMock(
            return_value={"status": "success"}
        )

        await _setup(hass)

        assert hass.states.get(OUTPUT_2) is None
        assert "on_max_brightness" not in hass.states.get(OUTPUT).attributes

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        update.assert_awaited_once_with("wled", {"preview_only": True})


def _mock_govee(mock_client, segments: list, sink: bool = False) -> None:
    """Make the wled fixture a 7-segment Govee light, with the dummy if `sink`."""

    devices: dict = _fixture("devices_data.json")
    devices["devices"]["wled"]["type"] = "govee"
    virtuals: dict = _fixture("virtuals_data.json")
    virtuals["virtuals"]["wled"] |= {
        "is_device": "wled",
        "pixel_count": 7,
        "segments": segments,
    }
    virtuals["virtuals"]["wled"]["config"]["preview_only"] = False

    if sink:
        code: str = "wled-output-off"
        devices["devices"][code] = devices["devices"]["wled"] | {
            "id": code,
            "type": "dummy",
        }
        virtuals["virtuals"][code] = json.loads(
            json.dumps(virtuals["virtuals"]["wled"])
        ) | {"id": code, "is_device": code}

    mock_client.return_value.devices = AsyncMock(return_value=devices)
    mock_client.return_value.virtuals = AsyncMock(return_value=virtuals)

    for method in (
        "add_device",
        "update_virtual_segments",
        "update_virtual_config",
        "force_color",
    ):
        setattr(
            mock_client.return_value,
            method,
            AsyncMock(return_value={"status": "success"}),
        )


@pytest.mark.asyncio
async def test_output_govee(hass: HomeAssistant) -> None:
    """A Govee light's Output moves its virtual to a dummy device and back."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_govee(mock_client, [["wled", 0, 6, False]])
        client = mock_client.return_value

        await _setup(hass)
        assert hass.states.get(OUTPUT).state == STATE_ON

        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )

        client.add_device.assert_awaited_once_with(
            "dummy", {"name": "wled-output-off", "pixel_count": 7}
        )
        client.update_virtual_segments.assert_awaited_once_with(
            "wled", [["wled-output-off", 0, 6, False]]
        )
        client.update_virtual_config.assert_not_awaited()
        client.force_color.assert_not_awaited()
        assert hass.states.get(OUTPUT).state == STATE_OFF

        client.update_virtual_segments.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )

        client.update_virtual_segments.assert_awaited_once_with(
            "wled", [["wled", 0, 6, False]]
        )
        assert hass.states.get(OUTPUT).state == STATE_ON

        # On while already on goes through the dummy, to restart the streaming.
        client.update_virtual_segments.reset_mock()
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_ON, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )

        assert [
            call.args[1][0][0]
            for call in client.update_virtual_segments.await_args_list
        ] == ["wled-output-off", "wled"]
        assert hass.states.get(OUTPUT).state == STATE_ON

        client.update_virtual_segments.side_effect = LedFxRequestError("Request error")
        with pytest.raises(HomeAssistantError):
            await hass.services.async_call(
                SWITCH_DOMAIN,
                SERVICE_TURN_OFF,
                {ATTR_ENTITY_ID: OUTPUT},
                blocking=True,
            )
        assert hass.states.get(OUTPUT).state == STATE_ON


@pytest.mark.asyncio
async def test_output_govee_off(hass: HomeAssistant) -> None:
    """A Govee virtual on its dummy reads as off; the dummy gets no entities."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        _mock_govee(mock_client, [["wled-output-off", 0, 6, False]], sink=True)

        await _setup(hass)

        assert hass.states.get(OUTPUT).state == STATE_OFF
        assert not [
            state for state in hass.states.async_all() if "output_off" in state.entity_id
        ]

        # The dummy is already there, so off again doesn't add another.
        await hass.services.async_call(
            SWITCH_DOMAIN, SERVICE_TURN_OFF, {ATTR_ENTITY_ID: OUTPUT}, blocking=True
        )
        mock_client.return_value.add_device.assert_not_awaited()


@pytest.mark.asyncio
async def test_client_segments(hass: HomeAssistant, httpx_mock: HTTPXMock) -> None:
    """Segment and device calls use LedFx's endpoints."""

    httpx_mock.add_response(
        text=json.dumps({"status": "success"}), method=Method.POST, is_reusable=True
    )
    client = LedFxClient(get_async_client(hass, False), MOCK_IP_ADDRESS, MOCK_PORT)

    await client.update_virtual_segments("wled", [["wled", 0, 6, False]])
    await client.add_device("dummy", {"name": "x", "pixel_count": 7})

    first, second = httpx_mock.get_requests(method=Method.POST)
    assert first.url == get_url("virtuals/wled")
    assert json.loads(first.content) == {"segments": [["wled", 0, 6, False]]}
    assert second.url == get_url("devices")
    assert json.loads(second.content) == {
        "type": "dummy",
        "config": {"name": "x", "pixel_count": 7},
    }
