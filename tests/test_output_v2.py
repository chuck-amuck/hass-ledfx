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
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.httpx_client import get_async_client
from httpx import Request
from pytest_homeassistant_custom_component.common import load_fixture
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
    """Each virtual's Output switch is the inverse of preview_only and sets it."""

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
