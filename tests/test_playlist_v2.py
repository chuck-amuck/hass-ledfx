"""Tests for LedFx playlists and the scene select (LedFx 2.2+)."""

# pylint: disable=no-member,protected-access

from __future__ import annotations

import json
from datetime import timedelta
from unittest.mock import AsyncMock, call, patch

import pytest
from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import SERVICE_PRESS
from homeassistant.components.select import ATTR_OPTION, SERVICE_SELECT_OPTION
from homeassistant.components.select import DOMAIN as SELECT_DOMAIN
from homeassistant.components.switch import DOMAIN as SWITCH_DOMAIN
from homeassistant.const import (
    ATTR_ENTITY_ID,
    SERVICE_TURN_OFF,
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.util.dt import utcnow
from httpx import Request
from pytest_homeassistant_custom_component.common import (
    async_fire_time_changed,
    load_fixture,
)
from pytest_httpx import HTTPXMock

from custom_components.ledfx.client import LedFxClient
from custom_components.ledfx.const import (
    ATTR_DEVICE_SW_VERSION,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    UPDATER,
)
from custom_components.ledfx.enum import Method
from custom_components.ledfx.exceptions import LedFxConnectionError
from custom_components.ledfx.updater import LedFxUpdater, scene_name, unique_names
from tests.setup import MOCK_IP_ADDRESS, MOCK_PORT, async_mock_client_2, async_setup, get_url

PLAYLIST = "select.ledfx_playlist"
SCENE = "select.ledfx_scene"
NEXT = "button.ledfx_playlist_next"
PREVIOUS = "button.ledfx_playlist_previous"
PLAYING = "switch.ledfx_playlist_playing"
CURRENT = "sensor.ledfx_current_scene"
NEXT_CHANGE = "sensor.ledfx_next_scene_change"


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


async def _tick(hass: HomeAssistant) -> None:
    async_fire_time_changed(
        hass, utcnow() + timedelta(seconds=DEFAULT_SCAN_INTERVAL + 1)
    )
    await hass.async_block_till_done()


@pytest.mark.asyncio
async def test_client_playlists(hass: HomeAssistant, httpx_mock: HTTPXMock) -> None:
    """GET /api/playlists has no status field; actions are PUTs with a body."""

    httpx_mock.add_response(text=load_fixture("playlists_data.json"), method=Method.GET)
    httpx_mock.add_response(
        text=load_fixture("playlist_state_idle_data.json"), method=Method.PUT
    )

    client = LedFxClient(get_async_client(hass, False), MOCK_IP_ADDRESS, MOCK_PORT)

    assert await client.playlists() == _fixture("playlists_data.json")
    assert await client.playlist_action("start", "chill") == _fixture(
        "playlist_state_idle_data.json"
    )

    request: Request | None = httpx_mock.get_request(method=Method.PUT)
    assert request is not None
    assert request.url == get_url("playlists")
    assert json.loads(request.content) == {"action": "start", "id": "chill"}


def test_scene_name() -> None:
    """Scene names are capitalised per word without str.title()'s apostrophe bug."""

    assert scene_name("new-scene", {"name": "New scene"}) == "New Scene"
    assert scene_name("nye", {"name": "New Year's Eve"}) == "New Year's Eve"
    assert scene_name("stp", {"name": "St. Patrick's"}) == "St. Patrick's"
    assert scene_name("july", {"name": "Fourth of July"}) == "Fourth of July"
    assert scene_name("of-mice", {"name": "of mice"}) == "Of Mice"
    assert scene_name("dj", {"name": "DJ mix"}) == "DJ Mix"
    assert scene_name("blade", {}) == "Blade"


def test_unique_names() -> None:
    """Duplicate and reserved names get the id appended."""

    assert unique_names({"a": "Chill", "b": "Chill", "off": "Off"}, {"Off"}) == {
        "a": "Chill",
        "b": "Chill (b)",
        "off": "Off (off)",
    }


@pytest.mark.asyncio
async def test_idle(hass: HomeAssistant) -> None:
    """No playlist running: the select reads Off and the controls are off."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)

        updater = await _setup(hass)

        assert updater.last_update_success
        # LedFx's own version, not the config file's configuration_version.
        assert updater.data[ATTR_DEVICE_SW_VERSION] == "0.10.7"

        state = hass.states.get(PLAYLIST)
        assert state.state == "Off"
        assert state.attributes["options"] == ["Off", "Chill Evening", "Off (off)"]

        state = hass.states.get(SCENE)
        assert state.attributes["options"] == ["Test"]

        assert hass.states.get(NEXT).state == STATE_UNAVAILABLE
        assert hass.states.get(PREVIOUS).state == STATE_UNAVAILABLE
        assert hass.states.get(PLAYING).state == STATE_UNAVAILABLE
        assert hass.states.get(CURRENT).attributes["playlist"] is None


@pytest.mark.asyncio
async def test_running_playlist(hass: HomeAssistant) -> None:
    """A running playlist shows its scene, position and next change."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        mock_client.return_value.playlist_action = AsyncMock(
            return_value=_fixture("playlist_state_active_data.json")
        )

        await _setup(hass)

        assert hass.states.get(PLAYLIST).state == "Chill Evening"
        assert hass.states.get(SCENE).state == "Test"
        assert hass.states.get(PLAYING).state == STATE_ON
        assert hass.states.get(NEXT).state != STATE_UNAVAILABLE

        state = hass.states.get(CURRENT)
        assert state.state == "Test"
        assert state.attributes["playlist"] == "Chill Evening"
        assert state.attributes["position"] == 1
        assert state.attributes["count"] == 1
        assert state.attributes["mode"] == "sequence"

        state = hass.states.get(NEXT_CHANGE)
        assert state.state not in (STATE_UNAVAILABLE, "unknown")

        # Recomputed every scan; small drift must not change the state.
        first: str = state.state
        await _tick(hass)
        assert hass.states.get(NEXT_CHANGE).state == first

        paused = _fixture("playlist_state_active_data.json")
        paused["data"]["state"]["paused"] = True
        mock_client.return_value.playlist_action = AsyncMock(return_value=paused)

        await _tick(hass)

        assert hass.states.get(PLAYING).state == STATE_OFF
        assert hass.states.get(NEXT_CHANGE).state == "unknown"


@pytest.mark.asyncio
async def test_controls(hass: HomeAssistant) -> None:
    """Selects, buttons and the switch send the matching playlist actions."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        action = mock_client.return_value.playlist_action = AsyncMock(
            return_value=_fixture("playlist_state_active_data.json")
        )
        run_scene = mock_client.return_value.run_scene = AsyncMock(
            return_value=_fixture("run_scene_data.json")
        )

        await _setup(hass)

        async def press(service_domain: str, service: str, entity_id: str, **data):
            action.reset_mock()
            await hass.services.async_call(
                service_domain,
                service,
                {ATTR_ENTITY_ID: entity_id} | data,
                blocking=True,
            )
            await hass.async_block_till_done()

        await press(SELECT_DOMAIN, SERVICE_SELECT_OPTION, PLAYLIST, option="Chill Evening")
        assert call("start", "chill") in action.call_args_list

        await press(SELECT_DOMAIN, SERVICE_SELECT_OPTION, PLAYLIST, option="Off")
        assert call("stop") in action.call_args_list

        await press(BUTTON_DOMAIN, SERVICE_PRESS, NEXT)
        assert call("next") in action.call_args_list

        await press(BUTTON_DOMAIN, SERVICE_PRESS, PREVIOUS)
        assert call("prev") in action.call_args_list

        await press(SWITCH_DOMAIN, SERVICE_TURN_OFF, PLAYING)
        assert call("pause") in action.call_args_list

        # Picking a scene stops the running playlist first.
        await press(SELECT_DOMAIN, SERVICE_SELECT_OPTION, SCENE, option="Test")
        assert call("stop") in action.call_args_list
        run_scene.assert_awaited_with("test")


@pytest.mark.asyncio
async def test_without_playlists(hass: HomeAssistant) -> None:
    """LedFx without /api/playlists still updates and gets no playlist entities."""

    with patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)
        mock_client.return_value.playlists = AsyncMock(side_effect=LedFxConnectionError)

        updater = await _setup(hass)

        assert updater.last_update_success
        assert hass.states.get(PLAYLIST) is None
        assert hass.states.get(SCENE) is not None


@pytest.mark.asyncio
async def test_deleted_scene_button_removed(hass: HomeAssistant) -> None:
    """A scene deleted in LedFx loses its button."""

    with patch(
        "custom_components.ledfx.updater.STATIC_REFRESH_INTERVAL", 0
    ), patch("custom_components.ledfx.updater.LedFxClient") as mock_client:
        await async_mock_client_2(mock_client)

        await _setup(hass)

        registry = er.async_get(hass)
        assert registry.async_get("button.ledfx_test") is not None

        mock_client.return_value.scenes = AsyncMock(
            return_value={"status": "success", "scenes": {}}
        )

        await _tick(hass)

        assert registry.async_get("button.ledfx_test") is None
        assert hass.states.get("button.ledfx_test") is None
