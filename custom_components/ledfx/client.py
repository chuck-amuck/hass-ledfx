"""LedFx API client."""

from __future__ import annotations

import json
import logging
from datetime import datetime
from typing import Any

from httpx import (
    USE_CLIENT_DEFAULT,
    AsyncClient,
    ConnectError,
    HTTPError,
    Response,
    TransportError,
)

from .const import (
    CLIENT_URL,
    DEFAULT_POST_TIMEOUT,
    DEFAULT_TIMEOUT,
    DIAGNOSTIC_CONTENT,
    DIAGNOSTIC_DATE_TIME,
    DIAGNOSTIC_MESSAGE,
)
from .enum import Method
from .exceptions import LedFxConnectionError, LedFxRequestError

_LOGGER = logging.getLogger(__name__)


# pylint: disable=too-many-public-methods,too-many-arguments
class LedFxClient:
    """LedFx API Client."""

    ip: str  # pylint: disable=invalid-name
    port: str

    _client: AsyncClient
    _auth: Any = USE_CLIENT_DEFAULT
    _timeout: int = DEFAULT_TIMEOUT

    _url: str

    def __init__(
        self,
        client: AsyncClient,
        ip: str,  # pylint: disable=invalid-name
        port: str,
        auth: Any = USE_CLIENT_DEFAULT,
        timeout: int = DEFAULT_TIMEOUT,
    ) -> None:
        """Initialize API client.

        :param client: AsyncClient: AsyncClient object
        :param ip: str: ip address
        :param port: str: port
        :param auth: Union[Tuple, USE_CLIENT_DEFAULT]: auth data
        :param timeout: int: Query execution timeout
        """

        ip = ip.removesuffix("/")
        self._client = client
        self.ip = ip  # pylint: disable=invalid-name
        self.port = port
        self._auth = auth
        self._timeout = timeout

        self._url = CLIENT_URL.format(ip=ip, port=port)

        self.diagnostics: dict[str, Any] = {}

    async def request(
        self,
        path: str,
        method: Method = Method.GET,
        body: dict | None = None,
        validate_field: str | tuple = "status",
    ) -> dict:
        """Request method.

        :param path: str: api path
        :param method: Method: api method
        :param body: dict | None: api body
        :param validate_field: str | tuple: validate field
        :return dict: dict with api data.
        """

        _timeout: int = (
            self._timeout
            if method == Method.GET
            else max(self._timeout, DEFAULT_POST_TIMEOUT)
        )
        _url: str = f"{self._url}/{path}"

        try:
            async with self._client as client:
                response: Response = await client.request(
                    method.value, _url, json=body, timeout=_timeout, auth=self._auth
                )

            self._debug("Successful request", _url, response.content, path)

            _data: dict = json.loads(response.content)
        except (
            HTTPError,
            ConnectError,
            TransportError,
            ValueError,
            TypeError,
            json.JSONDecodeError,
        ) as _e:  # pragma: no cover
            self._debug("Connection error", _url, _e, path)

            raise LedFxConnectionError("Connection error") from _e

        if validate_field == "status" and (
            validate_field not in _data or _data[validate_field] != "success"
        ):  # pragma: no cover
            self._debug("Invalid status received", _url, _data, path)

            raise LedFxRequestError("Request error")

        if (isinstance(validate_field, str) and validate_field not in _data) or (
            isinstance(validate_field, tuple)
            and not any(key for key in validate_field if key in _data)
        ):  # pragma: no cover
            self._debug("Invalid response received", _url, _data, path)

            raise LedFxRequestError("Request error")

        return _data

    async def info(self) -> dict:
        """info method.

        :return dict: dict with api data.
        """

        return await self.request("info", validate_field="url")

    async def devices(self) -> dict:
        """devices method.

        :return dict: dict with api data.
        """

        return await self.request("devices")

    async def virtuals(self) -> dict:
        """virtuals method.

        :return dict: dict with api data.
        """

        return await self.request("virtuals")

    async def scenes(self) -> dict:
        """scenes method.

        :return dict: dict with api data.
        """

        return await self.request("scenes")

    async def audio_devices(self) -> dict:
        """audio/devices method.

        :return dict: dict with api data.
        """

        return await self.request("audio/devices", validate_field="devices")

    async def schema(self) -> dict:
        """schema method.

        :return dict: dict with api data.
        """

        return await self.request("schema", validate_field="devices")

    async def config(self) -> dict:
        """config method.

        :return dict: dict with api data.
        """

        return await self.request(
            "config", validate_field=("config", "configuration_version")
        )

    async def colors(self) -> dict:
        """colors method.

        :return dict: dict with api data.
        """

        return await self.request("colors", validate_field="colors")

    async def device_on(
        self, device_code: str, effect: str, is_virtual: bool = False
    ) -> dict:
        """devices/effects on method.

        :param device_code: str: device code
        :param effect: str: effect code
        :param is_virtual: bool: Is virtual device
        :return dict: dict with api data.
        """

        prefix: str = "virtuals" if is_virtual else "devices"

        return await self.request(
            f"{prefix}/{device_code}/effects",
            Method.POST,
            {"config": {"active": True}, "type": effect},
        )

    async def device_off(self, device_code: str, is_virtual: bool = False) -> dict:
        """devices/effects off method.

        :param device_code: str: device code
        :param is_virtual: bool: Is virtual device
        :return dict: dict with api data.
        """

        prefix: str = "virtuals" if is_virtual else "devices"

        return await self.request(f"{prefix}/{device_code}/effects", Method.DELETE)

    async def preset(
        self,
        device_code: str,
        category: str,
        effect: str,
        preset: str,
        is_virtual: bool = False,
    ) -> dict:
        """devices/presets on method.

        :param device_code: str: device code
        :param category: str: preset category
        :param effect: str: effect code
        :param preset: str: preset code
        :param is_virtual: bool: Is virtual device
        :return dict: dict with api data.
        """

        prefix: str = "virtuals" if is_virtual else "devices"

        return await self.request(
            f"{prefix}/{device_code}/presets",
            Method.PUT,
            {"category": category, "effect_id": effect, "preset_id": preset},
        )

    async def effect(
        self, device_code: str, effect: str, config: dict, is_virtual: bool = False
    ) -> dict:
        """devices/effects update method.

        :param device_code: str: device code
        :param effect: str: effect code
        :param config: dict: effect config
        :param is_virtual: bool: Is virtual device
        :return dict: dict with api data.
        """

        prefix: str = "virtuals" if is_virtual else "devices"

        return await self.request(
            f"{prefix}/{device_code}/effects",
            Method.PUT,
            {"config": config, "type": effect},
        )

    async def set_audio_device(self, index: int, is_new: bool = False) -> dict:
        """audio/devices set method.

        :param index: int: device index
        :param is_new: bool: Is new api
        :return dict: dict with api data.
        """

        if is_new:
            return await self.request(
                "config", Method.PUT, {"audio": {"audio_device": index}}
            )

        return await self.request("audio/devices", Method.PUT, {"index": index})

    async def toggle_play_pause(self) -> None:
        """toggle play/pause method.
        """

        return await self.request("virtuals", Method.PUT)

    async def playlists(self) -> dict:
        """playlists method (LedFx 2.2+). The response has no status field.

        :return dict: dict with api data.
        """

        return await self.request("playlists", validate_field="playlists")

    async def playlist_action(
        self, action: str, playlist_id: str | None = None
    ) -> dict:
        """Run a playlist action: start (needs an id), stop, pause, resume,
        next, prev or state.

        :param action: str: action
        :param playlist_id: str | None: playlist id, for start
        :return dict: dict with api data.
        """

        body: dict = {"action": action}

        if playlist_id is not None:
            body["id"] = playlist_id

        return await self.request("playlists", Method.PUT, body)

    async def run_scene(self, scene_id: str) -> dict:
        """scenes run method.

        :param scene_id: str: scene id
        :return dict: dict with api data.
        """

        return await self.request(
            "scenes", Method.PUT, {"action": "activate", "id": scene_id}
        )

    async def update_config(self, config: dict) -> dict:
        """Update part of LedFx's core config, e.g. global_brightness.

        :param config: dict: keys to change
        :return dict: dict with api data.
        """

        return await self.request("config", Method.PUT, config)

    async def update_virtual_config(self, virtual_id: str, config: dict) -> dict:
        """Update part of a virtual's config; LedFx merges it into the rest.

        :param virtual_id: str: virtual id
        :param config: dict: keys to change
        :return dict: dict with api data.
        """

        return await self.request(
            "virtuals", Method.POST, {"id": virtual_id, "config": config}
        )

    async def update_virtual_segments(self, virtual_id: str, segments: list) -> dict:
        """Point a virtual at other device pixels.

        :param virtual_id: str: virtual id
        :param segments: list: [device id, first pixel, last pixel, inverted] each
        :return dict: dict with api data.
        """

        return await self.request(
            f"virtuals/{virtual_id}", Method.POST, {"segments": segments}
        )

    async def add_device(self, device_type: str, config: dict) -> dict:
        """Add a device (LedFx makes its virtual too).

        :param device_type: str: LedFx device type, e.g. dummy
        :param config: dict: device config, with its name
        :return dict: dict with api data.
        """

        return await self.request(
            "devices", Method.POST, {"type": device_type, "config": config}
        )

    async def force_color(self, virtual_id: str, color: str) -> dict:
        """Set every pixel of a virtual to one colour, once.

        :param virtual_id: str: virtual id
        :param color: str: colour, e.g. #000000
        :return dict: dict with api data.
        """

        return await self.request(
            f"virtuals_tools/{virtual_id}",
            Method.PUT,
            {"tool": "force_color", "color": color},
        )

    def _debug(self, message: str, url: str, content: Any, path: str) -> None:
        """Debug log

        :param message: str: Message
        :param url: str: URL
        :param content: Any: Content
        :param path: str: Path
        """

        _LOGGER.debug("%s (%s): %s", message, url, str(content))

        _content: dict | str = {}

        try:
            _content = json.loads(content)
        except (ValueError, TypeError):  # pragma: no cover
            _content = str(content)

        self.diagnostics[path] = {
            DIAGNOSTIC_DATE_TIME: datetime.now().replace(microsecond=0).isoformat(),
            DIAGNOSTIC_MESSAGE: message,
            DIAGNOSTIC_CONTENT: _content,
        }
