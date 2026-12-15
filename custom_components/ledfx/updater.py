"""LedFx data updater."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from functools import cached_property
from typing import Any, Final

from homeassistant.components.button import DOMAIN as BUTTON_DOMAIN
from homeassistant.components.button import ButtonEntityDescription
from homeassistant.components.light import LightEntityDescription
from homeassistant.components.number import NumberEntityDescription
from homeassistant.components.select import SelectEntityDescription
from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.components.switch import SwitchDeviceClass, SwitchEntityDescription
from homeassistant.components.text import TextEntityDescription
from homeassistant.const import PERCENTAGE
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers import event
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.entity import (
    EntityCategory,
    EntityDescription,
)
from homeassistant.helpers.httpx_client import get_async_client
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator
from homeassistant.util import utcnow
from httpx import USE_CLIENT_DEFAULT, codes

from .client import LedFxClient
from .const import (
    ATTR_ATTRIBUTES_SUFFIX,
    ATTR_CURRENT_SCENE,
    ATTR_GLOBAL_BRIGHTNESS,
    ATTR_GLOBAL_BRIGHTNESS_NAME,
    ATTR_OUTPUT,
    ATTR_OUTPUT_NAME,
    ATTR_PREVIEW_ONLY,
    ATTR_MAX_BRIGHTNESS,
    ATTR_IS_DEVICE,
    ATTR_CURRENT_SCENE_NAME,
    ATTR_DEVICE_SW_VERSION,
    ATTR_NEXT_SCENE_CHANGE,
    ATTR_NEXT_SCENE_CHANGE_NAME,
    ATTR_PLAYLIST_ACTIVE,
    ATTR_PLAYLIST_NEXT,
    ATTR_PLAYLIST_NEXT_NAME,
    ATTR_PLAYLIST_OFF,
    ATTR_PLAYLIST_PLAYING,
    ATTR_PLAYLIST_PLAYING_NAME,
    ATTR_PLAYLIST_PREVIOUS,
    ATTR_PLAYLIST_PREVIOUS_NAME,
    ATTR_SELECT_PLAYLIST,
    ATTR_SELECT_PLAYLIST_NAME,
    ATTR_SELECT_PLAYLIST_OPTIONS,
    ATTR_SELECT_SCENE,
    ATTR_SELECT_SCENE_NAME,
    ATTR_SELECT_SCENE_OPTIONS,
    ATTR_FIELD,
    ATTR_FIELD_EFFECTS,
    ATTR_FIELD_OPTIONS,
    ATTR_FIELD_TYPE,
    ATTR_LIGHT_BRIGHTNESS,
    ATTR_LIGHT_COLOR,
    ATTR_LIGHT_CONFIG,
    ATTR_LIGHT_CUSTOM_PRESETS,
    ATTR_LIGHT_DEFAULT_PRESETS,
    ATTR_LIGHT_EFFECT,
    ATTR_LIGHT_EFFECT_CONFIG,
    ATTR_LIGHT_EFFECTS,
    ATTR_LIGHT_STATE,
    ATTR_SELECT_AUDIO_INPUT,
    ATTR_SELECT_AUDIO_INPUT_OPTIONS,
    ATTR_SELECT_DEVICE_EFFECT,
    ATTR_SELECT_DEVICE_EFFECT_NAME,
    ATTR_SELECT_DEVICE_PRESET,
    ATTR_SELECT_DEVICE_PRESET_NAME,
    ATTR_STATE,
    DEFAULT_SCAN_INTERVAL,
    DEFAULT_TIMEOUT,
    DEVICE_TYPE_GOVEE,
    DOMAIN,
    MAINTAINER,
    NAME,
    OUTPUT_OFF_SUFFIX,
    STATIC_REFRESH_INTERVAL,
    SIGNAL_NEW_BUTTON,
    SIGNAL_NEW_DEVICE,
    SIGNAL_NEW_NUMBER,
    SIGNAL_NEW_SELECT,
    SIGNAL_NEW_SENSOR,
    SIGNAL_NEW_SWITCH,
    SIGNAL_NEW_TEXT,
    UPDATER,
)
from .enum import ActionType, Version
from .exceptions import LedFxConnectionError, LedFxError, LedFxRequestError

PREPARE_METHODS_V1: Final = (
    "config",
    "info",
    "colors",
    "schema",
    "devices",
    "audio_devices",
    "scenes",
    "playlists",
    "playlist_state",
)

# Only these change from moment to moment; the rest are fetched on
# STATIC_REFRESH_INTERVAL (or after a failure / a settings change from HA).
# The playlist state is about 100-500 bytes, so polling it every scan is cheap.
DYNAMIC_METHODS: Final = ("devices", "playlist_state")

# The next-scene-change timestamp is recomputed from remaining_ms on every scan;
# ignore drift below this so the sensor doesn't rewrite its state each poll.
NEXT_CHANGE_TOLERANCE: Final = timedelta(seconds=3)

_LOGGER = logging.getLogger(__name__)


# pylint: disable=too-many-branches,too-many-lines,too-many-arguments
class LedFxUpdater(DataUpdateCoordinator):
    """LedFx data updater for interaction with LedFX API."""

    version: Version = Version.V1

    client: LedFxClient
    code: codes = codes.BAD_GATEWAY
    ip: str
    port: str

    new_button_callback: CALLBACK_TYPE | None = None
    new_device_callback: CALLBACK_TYPE | None = None
    new_number_callback: CALLBACK_TYPE | None = None
    new_select_callback: CALLBACK_TYPE | None = None
    new_text_callback: CALLBACK_TYPE | None = None
    new_sensor_callback: CALLBACK_TYPE | None = None
    new_switch_callback: CALLBACK_TYPE | None = None

    _scan_interval: int
    _is_only_check: bool = False

    def __init__(
        self,
        hass: HomeAssistant,
        ip: str,
        port: str,
        auth: Any = USE_CLIENT_DEFAULT,
        scan_interval: int = DEFAULT_SCAN_INTERVAL,
        timeout: int = DEFAULT_TIMEOUT,
        is_only_check: bool = False,
    ) -> None:
        """Initialize updater.

        :rtype: object
        :param hass: HomeAssistant: Home Assistant object
        :param ip: str: ip address
        :param port: str: port
        :param auth: Any: Basic auth
        :param scan_interval: int: Update interval
        :param timeout: int: Query execution timeout
        :param is_only_check: bool: Only config flow
        """

        self.client = LedFxClient(
            get_async_client(hass, False),
            ip,
            port,
            auth,
            timeout,
        )

        self.ip = ip  # pylint: disable=invalid-name
        self.port = port

        self._scan_interval = scan_interval
        self._is_only_check = is_only_check

        if hass is not None:
            super().__init__(
                hass,
                _LOGGER,
                name=f"{NAME} updater",
                update_interval=self._update_interval,
                update_method=self.update,
            )

        self.data: dict[str, Any] = {}

        self.buttons: dict[str, LedFxEntityDescription] = {}
        self.devices: dict[str, LedFxEntityDescription] = {}
        self.numbers: dict[str, LedFxEntityDescription] = {}
        self.selects: dict[str, LedFxEntityDescription] = {}
        self.texts: dict[str, LedFxEntityDescription] = {}
        self.sensors: dict[str, LedFxEntityDescription] = {}
        self.switches: dict[str, LedFxEntityDescription] = {}
        # Last non-zero max_brightness of each slice its Output switch turned off.
        self.output_brightness: dict[str, float] = {}

        self.effect_properties: dict = {}
        self.colors: dict = {}
        self.gradients: dict = {}

        # Effect select presentation: options are "Category: Name" labels ordered
        # by category then name; the maps translate to/from the raw effect id
        # that LedFx expects on the wire.
        self.effect_options: list[str] = []
        self.effect_label_to_id: dict[str, str] = {}
        self.effect_id_to_label: dict[str, str] = {}

        self._is_first_update: bool = True

        self._static_refreshed_at: datetime | None = None
        self._virtuals_response: dict | None = None

    def request_static_refresh(self) -> None:
        """Refetch config/schema/colors/scenes on the next update."""

        self._static_refreshed_at = None

    def _is_static_due(self) -> bool:
        """Whether the slow-changing endpoints should be fetched this update.

        :return bool
        """

        if self._static_refreshed_at is None:
            return True

        return utcnow() - self._static_refreshed_at >= timedelta(
            seconds=STATIC_REFRESH_INTERVAL
        )

    async def async_stop(self) -> None:
        """Stop updater"""

        callbacks: list = [
            self.new_button_callback,
            self.new_device_callback,
            self.new_number_callback,
            self.new_select_callback,
            self.new_sensor_callback,
            self.new_switch_callback,
            self.new_text_callback,
        ]

        for _callback in callbacks:
            if _callback is not None:
                _callback()  # pylint: disable=not-callable

    @cached_property
    def _update_interval(self) -> timedelta:
        """Update interval

        :return timedelta: update_interval
        """

        return timedelta(seconds=self._scan_interval)

    async def update(self) -> dict:
        """Update LedFx information.

        :return dict: dict with LedFx data.
        """

        self.code = codes.OK

        _err: LedFxError | None = None

        is_static_due: bool = self._is_static_due()
        self._virtuals_response = None

        try:
            for method in PREPARE_METHODS_V1:
                if self._is_only_check and method != "config":
                    continue

                if method not in DYNAMIC_METHODS and not is_static_due:
                    continue

                await self._async_prepare(method, self.data)
        except LedFxConnectionError as _e:
            _err = _e

            self.code = codes.NOT_FOUND
        except LedFxRequestError as _e:
            _err = _e

            self.code = codes.FORBIDDEN
        else:
            if self._is_first_update:
                self._is_first_update = False

            if is_static_due:
                self._static_refreshed_at = utcnow()

        if not codes.is_success(self.code):
            # LedFx may have restarted or been reconfigured; reload everything
            # once it is reachable again.
            self.request_static_refresh()

        self.data[ATTR_STATE] = codes.is_success(self.code)

        if self.data[ATTR_STATE]:
            # The play/pause state comes from the virtuals list. Ask for it only
            # while LedFx answers: when it doesn't, this call fails too, and the
            # error must not escape the update.
            try:
                v_response: dict = (
                    self._virtuals_response or await self.client.virtuals()
                )
            except LedFxError as _e:
                self.code = (
                    codes.NOT_FOUND
                    if isinstance(_e, LedFxConnectionError)
                    else codes.FORBIDDEN
                )
                self.data[ATTR_STATE] = False
                self.request_static_refresh()
            else:
                self.data["paused"] = v_response["paused"]

        return self.data

    @cached_property
    def address(self) -> str:
        """Full address

        :return str
        """

        return f"{self.ip}:{self.port}"

    @property
    def device_info(self) -> DeviceInfo:
        """Device info.

        :return DeviceInfo: Service DeviceInfo.
        """

        return DeviceInfo(
            entry_type=DeviceEntryType.SERVICE,
            identifiers={(DOMAIN, self.address)},
            name=NAME,
            manufacturer=MAINTAINER,
            sw_version=self.data.get(ATTR_DEVICE_SW_VERSION, None),
            configuration_url=f"http://{self.address}/",
        )

    def schedule_refresh(self, offset: timedelta) -> None:
        """Schedule refresh.

        :param offset: timedelta
        """

        if self._unsub_refresh:  # type: ignore
            self._unsub_refresh()  # type: ignore
            self._unsub_refresh = None

        self._unsub_refresh = event.async_track_point_in_utc_time(
            self.hass,
            self._job,
            utcnow().replace(microsecond=0) + offset,
        )

    async def _async_prepare(self, method: str, data: dict) -> None:
        """Prepare data.

        :param method: str
        :param data: dict
        """

        action = getattr(self, f"_async_prepare_{method}")

        if action is not None:
            await action(data)

    async def _async_prepare_info(self, data: dict) -> None:
        """Prepare info.

        :param data: dict
        """

        # Runs after config on both API versions: on 2.x, config only gives the
        # config-file version (e.g. 2.3.6), and this replaces it with LedFx's.
        response: dict = await self.client.info()

        if "version" in response:
            data[ATTR_DEVICE_SW_VERSION] = response["version"]

    async def _async_prepare_colors(self, data: dict) -> None:
        """Prepare colors.

        :param data: dict
        """

        if self.version != Version.V2:
            return

        response: dict = await self.client.colors()

        colors: dict = {}
        gradients: dict = {}
        if "colors" in response:
            if "builtin" in response["colors"]:
                colors |= response["colors"]["builtin"]
            if "user" in response["colors"]:
                colors |= response["colors"]["user"]

        if "gradients" in response:
            if "builtin" in response["gradients"]:
                gradients |= response["gradients"]["builtin"]
            if "user" in response["gradients"]:
                gradients |= response["gradients"]["user"]

        self.colors = colors
        self.gradients = gradients

    async def _async_prepare_schema(self, data: dict) -> None:
        """Prepare schema.

        :param data: dict
        """

        response: dict = await self.client.schema()

        if "effects" in response and response["effects"]:
            data[ATTR_LIGHT_EFFECTS] = sorted(list(response["effects"].keys()))

            ordered: list[tuple[str, str, str]] = sorted(
                (
                    (
                        fields.get("category", "Other"),
                        fields.get("name", effect.title()),
                        effect,
                    )
                    for effect, fields in response["effects"].items()
                ),
                key=lambda item: (item[0].lower(), item[1].lower()),
            )

            self.effect_options = [f"{category}: {name}" for category, name, _ in ordered]
            self.effect_label_to_id = {
                f"{category}: {name}": effect for category, name, effect in ordered
            }
            self.effect_id_to_label = {
                effect: label
                for label, effect in self.effect_label_to_id.items()
            }

            for effect, fields in response["effects"].items():
                for code, parameter in fields["schema"]["properties"].items():
                    if code == "brightness" or (
                        self.version == Version.V2 and code == "background_color"
                    ):
                        continue

                    if code in self.effect_properties:
                        if (
                            effect
                            not in self.effect_properties[code][ATTR_FIELD_EFFECTS]
                        ):
                            self.effect_properties[code][ATTR_FIELD_EFFECTS].append(
                                effect
                            )

                        continue

                    field, field_type, options = self._build_entity(code, parameter)

                    if field:
                        self.effect_properties[code] = {
                            ATTR_FIELD: field,
                            ATTR_FIELD_TYPE: field_type,
                            ATTR_FIELD_OPTIONS: options,
                            ATTR_FIELD_EFFECTS: [effect],
                        }

        if (
            "audio" in response
            and "schema" in response["audio"]
            and "properties" in response["audio"]["schema"]
            and "audio_device" in response["audio"]["schema"]["properties"]
            and "enum" in response["audio"]["schema"]["properties"]["audio_device"]
        ):
            data[ATTR_SELECT_AUDIO_INPUT_OPTIONS] = dict(
                response["audio"]["schema"]["properties"]["audio_device"]["enum"]
            )

            if (
                isinstance(data[ATTR_SELECT_AUDIO_INPUT], int)
                and str(data[ATTR_SELECT_AUDIO_INPUT])
                in data[ATTR_SELECT_AUDIO_INPUT_OPTIONS]
            ):
                data[ATTR_SELECT_AUDIO_INPUT] = data[ATTR_SELECT_AUDIO_INPUT_OPTIONS][
                    str(data[ATTR_SELECT_AUDIO_INPUT])
                ]

    def _build_entity(
        self, code: str, entity_data: dict
    ) -> tuple[EntityDescription | None, str | None, list | None]:
        """Build entity

        :param code: str: Code
        :param entity_data: dict: Entity data
        :return tuple[EntityDescription | None, str | None, list | None]
        """

        if entity_data.get("type") == "boolean":
            return (
                SwitchEntityDescription(
                    key=code,
                    name=entity_data.get("title", code.title()),
                    device_class=SwitchDeviceClass.SWITCH,
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                ),
                "switch",
                None,
            )

        if entity_data.get("type") in ("integer", "number"):
            # LedFx schemas carry no explicit step. Use 1 for integers and a
            # fine step for floats; the previous behaviour derived the step from
            # `minimum`, producing coarse/fractional steps across many effects.
            is_int: bool = entity_data.get("type") == "integer"
            return (
                NumberEntityDescription(
                    key=code,
                    name=entity_data.get("title", code.title()),
                    native_max_value=float(entity_data.get("maximum", 0.0)),
                    native_min_value=float(entity_data.get("minimum", 0.0)),
                    native_step=1.0 if is_int else 0.01,
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                ),
                "number",
                None,
            )

        if entity_data.get("type") in ("string", "color"):
            enum: list = entity_data.get("enum", [])
            field_type: str = "select"

            if entity_data.get("type") == "color":
                enum = list(
                    self.gradients.keys()
                    if entity_data.get("gradient", False)
                    else self.colors.keys()
                )
                field_type = "color"

            # Free-text / path / dynamic string params (e.g. texter2d.text,
            # gifplayer.image_location, blender.foreground) carry no enum, so a
            # select is meaningless. Expose them as editable text entities.
            if entity_data.get("type") == "string" and not enum:
                return (
                    TextEntityDescription(
                        key=code,
                        name=entity_data.get("title", code.title()),
                        entity_category=EntityCategory.CONFIG,
                        entity_registry_enabled_default=False,
                    ),
                    "text",
                    None,
                )

            return (
                SelectEntityDescription(
                    key=code,
                    name=entity_data.get("title", code.title()),
                    entity_category=EntityCategory.CONFIG,
                    entity_registry_enabled_default=False,
                ),
                field_type,
                enum,
            )

        return None, None, None

    async def _async_prepare_config(self, data: dict) -> None:
        """Prepare config.

        :param data: dict
        """

        response: dict = await self.client.config()

        if "config" in response:
            await self._async_prepare_config_v1(data, response)

            return

        if "configuration_version" in response:
            self.version = Version.V2

            data[ATTR_DEVICE_SW_VERSION] = response["configuration_version"]

            await self._async_prepare_config_v2(data, response)

    async def _async_prepare_config_v1(self, data: dict, response: dict) -> None:
        """Prepare config V1.

        :param data: dict
        :param response: dict
        """

        if "audio" in response["config"]:
            for code, value in response["config"]["audio"].items():
                if code == "device_name":
                    data[ATTR_SELECT_AUDIO_INPUT] = response["config"]["audio"][
                        "device_name"
                    ]
                elif code != "device_index":
                    data[code] = value

                    if code in self.sensors:
                        continue

                    self.sensors[code] = LedFxEntityDescription(
                        description=SensorEntityDescription(
                            key=code,
                            name=code.replace("_", " ").title(),
                            state_class=SensorStateClass.TOTAL,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            entity_registry_enabled_default=False,
                        ),
                        device_info=self.device_info,
                    )

                    if self.new_sensor_callback:
                        async_dispatcher_send(
                            self.hass, SIGNAL_NEW_SENSOR, self.sensors[code]
                        )

        if (
            "default_presets" in response["config"]
            and response["config"]["default_presets"]
        ):
            data[ATTR_LIGHT_DEFAULT_PRESETS] = {
                effect: sorted(list(presets.keys()))
                for effect, presets in response["config"]["default_presets"].items()
            }

        if (
            "custom_presets" in response["config"]
            and response["config"]["custom_presets"]
        ):
            data[ATTR_LIGHT_CUSTOM_PRESETS] = {
                effect: sorted(list(presets.keys()))
                for effect, presets in response["config"]["custom_presets"].items()
            }

    async def _async_prepare_config_v2(self, data: dict, response: dict) -> None:
        """Prepare config V2.

        :param data: dict
        :param response: dict
        """

        if "audio" in response:
            for code, value in response["audio"].items():
                if code == "audio_device":
                    data[ATTR_SELECT_AUDIO_INPUT] = int(
                        response["audio"]["audio_device"]
                    )
                elif code != "device_index":
                    data[code] = value

                    if code in self.sensors:
                        continue

                    self.sensors[code] = LedFxEntityDescription(
                        description=SensorEntityDescription(
                            key=code,
                            name=code.replace("_", " ").title(),
                            state_class=SensorStateClass.TOTAL,
                            entity_category=EntityCategory.DIAGNOSTIC,
                            entity_registry_enabled_default=False,
                        ),
                        device_info=self.device_info,
                    )

                    if self.new_sensor_callback:
                        async_dispatcher_send(
                            self.hass, SIGNAL_NEW_SENSOR, self.sensors[code]
                        )

        if ATTR_GLOBAL_BRIGHTNESS in response:
            data[ATTR_GLOBAL_BRIGHTNESS] = float(response[ATTR_GLOBAL_BRIGHTNESS])

            self._add_global_brightness_entity()

        if "ledfx_presets" in response and response["ledfx_presets"]:
            data[ATTR_LIGHT_DEFAULT_PRESETS] = {
                effect: sorted(list(presets.keys()))
                for effect, presets in response["ledfx_presets"].items()
            }

        if "user_presets" in response and response["user_presets"]:
            data[ATTR_LIGHT_CUSTOM_PRESETS] = {
                effect: sorted(list(presets.keys()))
                for effect, presets in response["user_presets"].items()
            }

    def _add_global_brightness_entity(self) -> None:
        """Register the global brightness number once."""

        if ATTR_GLOBAL_BRIGHTNESS in self.numbers:
            return

        self.numbers[ATTR_GLOBAL_BRIGHTNESS] = LedFxEntityDescription(
            description=NumberEntityDescription(
                key=ATTR_GLOBAL_BRIGHTNESS,
                name=ATTR_GLOBAL_BRIGHTNESS_NAME,
                icon="mdi:brightness-6",
                native_min_value=0,
                native_max_value=100,
                native_step=1,
                native_unit_of_measurement=PERCENTAGE,
                entity_registry_enabled_default=True,
            ),
            type=ActionType.GLOBAL_BRIGHTNESS,
            device_info=self.device_info,
        )

        if self.new_number_callback:
            async_dispatcher_send(
                self.hass, SIGNAL_NEW_NUMBER, self.numbers[ATTR_GLOBAL_BRIGHTNESS]
            )

    def _add_output_entity(
        self, data: dict, code: str, virtual: dict, device_info: DeviceInfo
    ) -> None:
        """Track a virtual's output and register its switch.

        A virtual that is a whole device sends while it isn't preview_only. A
        slice of a device (is_device false, e.g. one WLED segment) must keep
        sending: LedFx flushes a shared device only when its priority virtual
        updates, and a preview_only virtual never does, so a quiet first slice
        would stop the whole device. A slice is "off" while max_brightness is 0.
        A Govee light is "off" while its virtual points at a dummy device.

        :param data: dict
        :param code: str: Device code
        :param virtual: dict: Virtual
        :param device_info: DeviceInfo: Device Info object
        """

        config: dict = virtual.get("config", {})

        if ATTR_PREVIEW_ONLY not in config:
            return

        is_slice: bool = not virtual.get(ATTR_IS_DEVICE, True)
        brightness: float = float(config.get(ATTR_MAX_BRIGHTNESS, 1))
        data[f"{code}_{ATTR_OUTPUT}_slice"] = is_slice
        data[f"{code}_{ATTR_OUTPUT}"] = not config[ATTR_PREVIEW_ONLY] and (
            not is_slice or brightness > 0
        )

        if not is_slice and virtual.get("type") == DEVICE_TYPE_GOVEE:
            data[f"{code}_{ATTR_OUTPUT}_govee"] = (
                virtual[ATTR_IS_DEVICE],
                int(virtual.get("pixel_count", 1)),
            )
            data[f"{code}_{ATTR_OUTPUT}"] = not config[ATTR_PREVIEW_ONLY] and any(
                segment[0] == virtual[ATTR_IS_DEVICE]
                for segment in virtual.get("segments", [])
            )

        if is_slice and brightness > 0:
            # What Output on puts back after off, including a value set in LedFx.
            self.output_brightness[code] = brightness

        field_key: str = f"{code}_{ATTR_OUTPUT}"
        if field_key in self.switches:
            return

        self.switches[field_key] = LedFxEntityDescription(
            description=SwitchEntityDescription(
                key=ATTR_OUTPUT,
                name=ATTR_OUTPUT_NAME,
                icon="mdi:led-strip-variant",
                device_class=SwitchDeviceClass.SWITCH,
                entity_registry_enabled_default=True,
            ),
            type=ActionType.OUTPUT,
            device_info=device_info,
            device_code=code,
        )

        if self.new_switch_callback:
            async_dispatcher_send(
                self.hass, SIGNAL_NEW_SWITCH, self.switches[field_key]
            )

    async def _async_prepare_devices(self, data: dict) -> None:
        """Prepare devices.

        :param data: dict
        """

        response: dict = await self.client.devices()

        if "devices" not in response or not response["devices"]:  # pragma: no cover
            return

        if self.version == Version.V1:
            self._build_device(data, response["devices"])

            return

        v_response: dict = await self.client.virtuals()
        self._virtuals_response = v_response

        if "virtuals" not in v_response:  # pragma: no cover
            return

        # A virtual removed in LedFx: its Output switch goes unavailable instead
        # of keeping its last state (it comes back if the virtual does).
        for field_key, switch in self.switches.items():
            if (
                switch.type == ActionType.OUTPUT
                and switch.device_code not in (v_response["virtuals"] or {})
            ):
                data.pop(field_key, None)

        if v_response["virtuals"]:
            devices: dict = {}
            for key, virtual in v_response["virtuals"].items():
                if key.endswith(OUTPUT_OFF_SUFFIX):
                    # Where a Govee light's virtual points while its output is off.
                    continue

                devices[key] = virtual

                if (
                    virtual.get("is_device")
                    and virtual.get("is_device", "") in response["devices"]
                ):
                    devices[key]["config"] |= {
                        code: value
                        for code, value in response["devices"][
                            virtual.get("is_device")
                        ]["config"].items()
                        if code == "ip_address"
                    }
                    devices[key]["type"] = response["devices"][
                        virtual.get("is_device")
                    ]["type"]

            self._build_device(data, devices)

    def _build_device(self, data: dict, devices: dict) -> None:
        """Build device

        :param data: dict
        :param devices: dict
        """

        for code, device in devices.items():
            data[f"{code}_{ATTR_LIGHT_STATE}"] = bool(
                "effect" in device and device["effect"]
            )

            if data[f"{code}_{ATTR_LIGHT_STATE}"]:
                data |= {
                    f"{code}_{ATTR_LIGHT_BRIGHTNESS}": convert_brightness(
                        float(device["effect"]["config"]["brightness"]), True
                    ),
                    f"{code}_{ATTR_LIGHT_EFFECT}": device["effect"].get("type"),
                    f"{code}_{ATTR_LIGHT_EFFECT_CONFIG}": self._convert_effect_config(
                        device["effect"]["config"]
                    ),
                }
            else:
                data |= {
                    f"{code}_{ATTR_LIGHT_BRIGHTNESS}": 0,
                    f"{code}_{ATTR_LIGHT_EFFECT}": data.get(ATTR_LIGHT_EFFECTS, ["-"])[
                        0
                    ],
                    f"{code}_{ATTR_LIGHT_EFFECT_CONFIG}": {},
                }

            if self.version == Version.V2:
                data |= {
                    f"{code}_{ATTR_LIGHT_COLOR}": device["effect"]["config"].get(
                        "background_color"
                    )
                    if data[f"{code}_{ATTR_LIGHT_STATE}"]
                    else None
                }

            data[f"{code}_{ATTR_LIGHT_CONFIG}"] = {
                config: value
                for config, value in device.get("config", {}).items()
                if config not in ["icon_name", "name"]
            }

            device_config: dict = device.get("config", {})
            device_info: DeviceInfo = DeviceInfo(
                identifiers={
                    (DOMAIN, device_config.get("ip_address", f"{self.address}-{code}"))
                },
                name=device_config.get("name", code),
                model=device_config.get("type"),
                configuration_url=f"http://{self.address}/devices/{code}",
            )

            self._prepare_device_fields(code, device_info)
            self._add_output_entity(data, code, device, device_info)

            for select_key, select_name, select_icon, select_type in (
                (
                    ATTR_SELECT_DEVICE_EFFECT,
                    ATTR_SELECT_DEVICE_EFFECT_NAME,
                    "mdi:auto-fix",
                    ActionType.DEVICE_EFFECT,
                ),
                (
                    ATTR_SELECT_DEVICE_PRESET,
                    ATTR_SELECT_DEVICE_PRESET_NAME,
                    "mdi:playlist-star",
                    ActionType.DEVICE_PRESET,
                ),
            ):
                field_key: str = f"{code}_{select_key}"
                if field_key in self.selects:
                    continue

                self.selects[field_key] = LedFxEntityDescription(
                    description=SelectEntityDescription(
                        key=select_key,
                        name=select_name,
                        icon=select_icon,
                        entity_category=EntityCategory.CONFIG,
                        entity_registry_enabled_default=True,
                    ),
                    type=select_type,
                    device_info=device_info,
                    device_code=code,
                )

                if self.new_select_callback:
                    async_dispatcher_send(
                        self.hass, SIGNAL_NEW_SELECT, self.selects[field_key]
                    )

            if code in self.devices:
                continue

            icon: str = device_config.get("icon_name", "")

            self.devices[code] = LedFxEntityDescription(
                description=LightEntityDescription(
                    key=code,
                    name=device_config.get("name", code),
                    icon=icon if icon.startswith("mdi:") else "mdi:led-strip-variant",
                    entity_registry_enabled_default=True,
                ),
                type=ActionType.DEVICE,
                device_info=device_info,
            )

            if self.new_device_callback:
                async_dispatcher_send(self.hass, SIGNAL_NEW_DEVICE, self.devices[code])

    def _convert_effect_config(self, config: dict) -> dict:
        """Convert effect config

        :param config: dict
        :return dict
        """

        for code, value in config.items():
            if (
                code in self.effect_properties
                and self.effect_properties[code][ATTR_FIELD_TYPE] == "color"
            ):
                colors = self.colors if value in self.colors else self.gradients
                for name, color in colors.items():
                    if color == value:
                        config[code] = name

                        break

        return config

    def _prepare_device_fields(self, code: str, device_info: DeviceInfo) -> None:
        """Prepare device fields

        :param code: str: Device code
        :param device_info: DeviceInfo: Device Info object
        """

        for prop, info in self.effect_properties.items():
            field: LedFxEntityDescription | None = None
            signal: str | None = None

            if isinstance(info[ATTR_FIELD], NumberEntityDescription):
                if f"{code}_{prop}" in self.numbers:
                    continue

                field = self.numbers[f"{code}_{prop}"] = LedFxEntityDescription(
                    description=info[ATTR_FIELD],
                    type=ActionType.DEVICE,
                    device_info=device_info,
                    device_code=code,
                    extra={
                        ATTR_FIELD_EFFECTS: sorted(info.get(ATTR_FIELD_EFFECTS, {})),
                        ATTR_FIELD_TYPE: info.get(ATTR_FIELD_TYPE),
                    },
                )

                if self.new_number_callback:
                    signal = SIGNAL_NEW_NUMBER
            elif isinstance(info[ATTR_FIELD], SwitchEntityDescription):
                if f"{code}_{prop}" in self.switches:
                    continue

                field = self.switches[f"{code}_{prop}"] = LedFxEntityDescription(
                    description=info[ATTR_FIELD],
                    type=ActionType.DEVICE,
                    device_info=device_info,
                    device_code=code,
                    extra={
                        ATTR_FIELD_EFFECTS: sorted(info.get(ATTR_FIELD_EFFECTS, {})),
                        ATTR_FIELD_TYPE: info.get(ATTR_FIELD_TYPE),
                    },
                )

                if self.new_switch_callback:
                    signal = SIGNAL_NEW_SWITCH
            elif isinstance(info[ATTR_FIELD], SelectEntityDescription):
                if f"{code}_{prop}" in self.selects:
                    continue

                field = self.selects[f"{code}_{prop}"] = LedFxEntityDescription(
                    description=info[ATTR_FIELD],
                    type=ActionType.DEVICE,
                    device_info=device_info,
                    device_code=code,
                    extra={
                        ATTR_FIELD_EFFECTS: sorted(info.get(ATTR_FIELD_EFFECTS, [])),
                        ATTR_FIELD_OPTIONS: sorted(info.get(ATTR_FIELD_OPTIONS, [])),
                        ATTR_FIELD_TYPE: info.get(ATTR_FIELD_TYPE),
                    },
                )

                if self.new_select_callback:
                    signal = SIGNAL_NEW_SELECT
            elif isinstance(info[ATTR_FIELD], TextEntityDescription):
                if f"{code}_{prop}" in self.texts:
                    continue

                field = self.texts[f"{code}_{prop}"] = LedFxEntityDescription(
                    description=info[ATTR_FIELD],
                    type=ActionType.DEVICE,
                    device_info=device_info,
                    device_code=code,
                    extra={
                        ATTR_FIELD_EFFECTS: sorted(info.get(ATTR_FIELD_EFFECTS, {})),
                        ATTR_FIELD_TYPE: info.get(ATTR_FIELD_TYPE),
                    },
                )

                if self.new_text_callback:
                    signal = SIGNAL_NEW_TEXT

            if field is not None and signal is not None:
                async_dispatcher_send(
                    self.hass,
                    signal,
                    field,
                )

    async def _async_prepare_audio_devices(self, data: dict) -> None:
        """Prepare audio_devices.

        :param data: dict
        """

        if self.version != Version.V1:
            return

        response: dict = await self.client.audio_devices()

        if "devices" in response:
            data[ATTR_SELECT_AUDIO_INPUT_OPTIONS] = dict(response["devices"])

    async def _async_prepare_scenes(self, data: dict) -> None:
        """Prepare scenes.

        :param data: dict
        """

        response: dict = await self.client.scenes()

        if "scenes" not in response:
            return

        scenes: dict = response["scenes"] or {}

        self._remove_stale_scene_buttons(scenes)

        names: dict[str, str] = unique_names(
            {code: scene_name(code, scene) for code, scene in scenes.items()}
        )
        data[ATTR_SELECT_SCENE_OPTIONS] = names

        # Outside a playlist, the scene LedFx marks active is the current one.
        # A playlist's scene comes from the playlist state instead.
        if not data.get(ATTR_PLAYLIST_ACTIVE):
            active: list = [
                names[code] for code, scene in scenes.items() if scene.get("active")
            ]

            if active:
                data[ATTR_SELECT_SCENE] = data[ATTR_CURRENT_SCENE] = active[0]

        for code in scenes:
            if code in self.buttons:
                continue

            self.buttons[code] = LedFxEntityDescription(
                description=ButtonEntityDescription(
                    key=code,
                    name=names[code],
                    icon="mdi:image",
                    entity_registry_enabled_default=True,
                ),
                type=ActionType.SCENE,
                device_info=self.device_info,
            )

            if self.new_button_callback:
                async_dispatcher_send(self.hass, SIGNAL_NEW_BUTTON, self.buttons[code])

        if names and ATTR_SELECT_SCENE not in self.selects:
            self.selects[ATTR_SELECT_SCENE] = LedFxEntityDescription(
                description=SelectEntityDescription(
                    key=ATTR_SELECT_SCENE,
                    name=ATTR_SELECT_SCENE_NAME,
                    icon="mdi:palette",
                    entity_registry_enabled_default=True,
                ),
                device_info=self.device_info,
            )

            if self.new_select_callback:
                async_dispatcher_send(
                    self.hass, SIGNAL_NEW_SELECT, self.selects[ATTR_SELECT_SCENE]
                )

    def _remove_stale_scene_buttons(self, scenes: dict) -> None:
        """Remove the buttons of scenes that were deleted in LedFx.

        :param scenes: dict: scenes LedFx reports now
        """

        stale: list = [
            code
            for code, button in self.buttons.items()
            if button.type == ActionType.SCENE and code not in scenes
        ]

        if not stale:
            return

        entry_id: str | None = (
            self.config_entry.entry_id
            if getattr(self, "config_entry", None) is not None
            else None
        )
        registry: er.EntityRegistry | None = (
            er.async_get(self.hass) if self.hass is not None else None
        )

        for code in stale:
            del self.buttons[code]

            if registry is None or entry_id is None:
                continue

            # Matches the unique ID button.py gives scene buttons.
            if entity_id := registry.async_get_entity_id(
                BUTTON_DOMAIN, DOMAIN, f"{entry_id}-{code}"
            ):
                registry.async_remove(entity_id)

    async def _async_prepare_playlists(self, data: dict) -> None:
        """Prepare playlists (LedFx 2.2+).

        An instance without playlists gets no playlist entities.

        :param data: dict
        """

        if self.version != Version.V2:
            return

        try:
            response: dict = await self.client.playlists()
        except LedFxError as _e:
            # Older LedFx has no /api/playlists. If LedFx is down instead, the
            # config request before this one has already failed the update.
            _LOGGER.debug("No playlists from LedFx: %r", _e)
            data[ATTR_SELECT_PLAYLIST_OPTIONS] = {}

            return

        playlists: dict = response.get("playlists") or {}

        data[ATTR_SELECT_PLAYLIST_OPTIONS] = {"": ATTR_PLAYLIST_OFF} | unique_names(
            {
                code: str(playlist.get("name") or code)
                for code, playlist in playlists.items()
            },
            reserved={ATTR_PLAYLIST_OFF},
        )

        self._add_playlist_entities()

    def _add_playlist_entities(self) -> None:
        """Register the playlist entities once."""

        if ATTR_SELECT_PLAYLIST in self.selects:
            return

        self.selects[ATTR_SELECT_PLAYLIST] = LedFxEntityDescription(
            description=SelectEntityDescription(
                key=ATTR_SELECT_PLAYLIST,
                name=ATTR_SELECT_PLAYLIST_NAME,
                icon="mdi:playlist-play",
                entity_registry_enabled_default=True,
            ),
            device_info=self.device_info,
        )

        for key, name, icon, action in (
            (
                ATTR_PLAYLIST_NEXT,
                ATTR_PLAYLIST_NEXT_NAME,
                "mdi:skip-next",
                ActionType.PLAYLIST_NEXT,
            ),
            (
                ATTR_PLAYLIST_PREVIOUS,
                ATTR_PLAYLIST_PREVIOUS_NAME,
                "mdi:skip-previous",
                ActionType.PLAYLIST_PREVIOUS,
            ),
        ):
            self.buttons[key] = LedFxEntityDescription(
                description=ButtonEntityDescription(
                    key=key,
                    name=name,
                    icon=icon,
                    entity_registry_enabled_default=True,
                ),
                type=action,
                device_info=self.device_info,
            )

        self.switches[ATTR_PLAYLIST_PLAYING] = LedFxEntityDescription(
            description=SwitchEntityDescription(
                key=ATTR_PLAYLIST_PLAYING,
                name=ATTR_PLAYLIST_PLAYING_NAME,
                icon="mdi:play-pause",
                device_class=SwitchDeviceClass.SWITCH,
                entity_registry_enabled_default=True,
            ),
            type=ActionType.PLAYLIST,
            device_info=self.device_info,
        )

        self.sensors[ATTR_CURRENT_SCENE] = LedFxEntityDescription(
            description=SensorEntityDescription(
                key=ATTR_CURRENT_SCENE,
                name=ATTR_CURRENT_SCENE_NAME,
                icon="mdi:image",
                entity_registry_enabled_default=True,
            ),
            device_info=self.device_info,
        )
        self.sensors[ATTR_NEXT_SCENE_CHANGE] = LedFxEntityDescription(
            description=SensorEntityDescription(
                key=ATTR_NEXT_SCENE_CHANGE,
                name=ATTR_NEXT_SCENE_CHANGE_NAME,
                icon="mdi:timer-outline",
                device_class=SensorDeviceClass.TIMESTAMP,
                entity_registry_enabled_default=True,
            ),
            device_info=self.device_info,
        )

        for signal, callback_, entity in (
            (
                SIGNAL_NEW_SELECT,
                self.new_select_callback,
                self.selects[ATTR_SELECT_PLAYLIST],
            ),
            (SIGNAL_NEW_BUTTON, self.new_button_callback, self.buttons[ATTR_PLAYLIST_NEXT]),
            (
                SIGNAL_NEW_BUTTON,
                self.new_button_callback,
                self.buttons[ATTR_PLAYLIST_PREVIOUS],
            ),
            (
                SIGNAL_NEW_SWITCH,
                self.new_switch_callback,
                self.switches[ATTR_PLAYLIST_PLAYING],
            ),
            (SIGNAL_NEW_SENSOR, self.new_sensor_callback, self.sensors[ATTR_CURRENT_SCENE]),
            (
                SIGNAL_NEW_SENSOR,
                self.new_sensor_callback,
                self.sensors[ATTR_NEXT_SCENE_CHANGE],
            ),
        ):
            if callback_:
                async_dispatcher_send(self.hass, signal, entity)

    async def _async_prepare_playlist_state(self, data: dict) -> None:
        """Prepare the running playlist's state.

        :param data: dict
        """

        if self.version != Version.V2 or not data.get(ATTR_SELECT_PLAYLIST_OPTIONS):
            return

        try:
            response: dict = await self.client.playlist_action("state")
        except LedFxError as _e:
            _LOGGER.debug("Playlist state error: %r", _e)

            return

        state: dict = (response.get("data") or {}).get("state") or {}
        playlist_id: str | None = state.get("active_playlist")

        if not playlist_id:
            data[ATTR_SELECT_PLAYLIST] = ATTR_PLAYLIST_OFF
            data[ATTR_PLAYLIST_ACTIVE] = False
            data[ATTR_PLAYLIST_PLAYING] = False
            data[ATTR_NEXT_SCENE_CHANGE] = None
            data[f"{ATTR_CURRENT_SCENE}{ATTR_ATTRIBUTES_SUFFIX}"] = {
                ATTR_SELECT_PLAYLIST: None
            }

            return

        playlist_name: str = data[ATTR_SELECT_PLAYLIST_OPTIONS].get(
            playlist_id, playlist_id
        )
        scene_id: str | None = state.get("scene_id")
        scenes: list = state.get("scenes") or []
        paused: bool = bool(state.get("paused"))

        data[ATTR_SELECT_PLAYLIST] = playlist_name
        data[ATTR_PLAYLIST_ACTIVE] = True
        data[ATTR_PLAYLIST_PLAYING] = not paused

        if scene_id:
            data[ATTR_SELECT_SCENE] = data[ATTR_CURRENT_SCENE] = data.get(
                ATTR_SELECT_SCENE_OPTIONS, {}
            ).get(scene_id, scene_id)

        data[f"{ATTR_CURRENT_SCENE}{ATTR_ATTRIBUTES_SUFFIX}"] = {
            ATTR_SELECT_PLAYLIST: playlist_name,
            "position": (int(state.get("index") or 0) % len(scenes)) + 1
            if scenes
            else None,
            "count": len(scenes),
            "mode": state.get("mode"),
        }

        remaining: Any = state.get("remaining_ms")

        if paused or remaining is None:
            data[ATTR_NEXT_SCENE_CHANGE] = None

            return

        next_change: datetime = (
            utcnow() + timedelta(milliseconds=int(remaining))
        ).replace(microsecond=0)
        previous: datetime | None = data.get(ATTR_NEXT_SCENE_CHANGE)

        if previous is None or abs(next_change - previous) > NEXT_CHANGE_TOLERANCE:
            data[ATTR_NEXT_SCENE_CHANGE] = next_change


SMALL_WORDS = frozenset({"a", "an", "and", "at", "by", "for", "in", "of", "on", "or", "the", "to"})


def scene_name(code: str, scene: dict) -> str:
    """Display name of a scene: its LedFx name with each word capitalised,
    as the scene buttons always were. Unlike str.title(), it keeps letters
    after an apostrophe ("New Year's Eve"), the rest of each word
    ("DJ Mix") and short joining words ("Fourth of July") as written.

    :param code: str: scene id
    :param scene: dict: scene
    :return str
    """

    words = str(scene.get("name") or code).split(" ")
    return " ".join(
        word.lower() if index and word.lower() in SMALL_WORDS else word[:1].upper() + word[1:]
        for index, word in enumerate(words)
    )


def unique_names(names: dict[str, str], reserved: set | None = None) -> dict[str, str]:
    """Make display names unique so a select option maps back to one id.

    :param names: dict: {id: name}
    :param reserved: set | None: names already taken (e.g. "Off")
    :return dict: {id: unique name}
    """

    taken: set = set(reserved or ())
    result: dict[str, str] = {}

    for code, name in names.items():
        unique: str = name if name not in taken else f"{name} ({code})"
        taken.add(unique)
        result[code] = unique

    return result


@dataclass
class LedFxEntityDescription:
    """LedFx entity description."""

    description: EntityDescription
    device_info: DeviceInfo
    device_code: str | None = None
    type: ActionType = ActionType.DEFAULT
    extra: dict | None = None


def convert_brightness(brightness: float, is_reverse: bool = False) -> float:
    """Convert brightness

    :param brightness: float
    :param is_reverse: bool
    :return: float
    """

    if is_reverse:
        return min(float(math.ceil(brightness * 100 * 2.55)), 255)

    # pylint: disable=consider-using-f-string
    return float("{:.1f}".format(min(float(brightness / 100 / 2.55), 1.0)))


@callback
def async_get_updater(hass: HomeAssistant, identifier: str) -> LedFxUpdater:
    """Return LedFxUpdater for ip address or entry id.

    :param hass: HomeAssistant
    :param identifier: str
    :return LedFxUpdater
    """

    if (
        DOMAIN not in hass.data
        or identifier not in hass.data[DOMAIN]
        or UPDATER not in hass.data[DOMAIN][identifier]
    ):
        raise ValueError(f"Integration with identifier: {identifier} not found.")

    return hass.data[DOMAIN][identifier][UPDATER]
