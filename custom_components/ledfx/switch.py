"""Switch component."""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.switch import ENTITY_ID_FORMAT, SwitchEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import RestoreEntity

from .const import (
    ATTR_DEVICE,
    ATTR_FIELD_EFFECTS,
    ATTR_LIGHT_CONFIG,
    ATTR_MAX_BRIGHTNESS,
    ATTR_FIELD_TYPE,
    ATTR_LIGHT_EFFECT,
    ATTR_LIGHT_EFFECT_CONFIG,
    ATTR_LIGHT_STATE,
    ATTR_ON_MAX_BRIGHTNESS,
    ATTR_OUTPUT,
    ATTR_PLAYLIST_ACTIVE,
    ATTR_PLAYLIST_PLAYING,
    ATTR_PREVIEW_ONLY,
    ATTR_STATE,
    OUTPUT_OFF_SUFFIX,
    SIGNAL_NEW_SWITCH,
    SWITCH_ICONS,
)
from .entity import LedFxEntity
from .enum import ActionType
from .exceptions import LedFxError
from .helper import generate_entity_id
from .updater import LedFxEntityDescription, LedFxUpdater, async_get_updater

PARALLEL_UPDATES = 0

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    config_entry: ConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    """Set up LedFx number entry.

    :param hass: HomeAssistant: Home Assistant object
    :param config_entry: ConfigEntry: ConfigEntry object
    :param async_add_entities: AddEntitiesCallback: AddEntitiesCallback callback object
    """

    updater: LedFxUpdater = async_get_updater(hass, config_entry.entry_id)

    @callback
    def add_switch(entity: LedFxEntityDescription) -> None:
        """Add switch.

        :param entity: LedFxEntityDescription: Sensor object
        """

        async_add_entities(
            [
                LedFxSwitch(
                    f"{config_entry.entry_id}-{entity.description.key}"
                    if entity.type == ActionType.PLAYLIST
                    else f"{config_entry.entry_id}-{entity.device_code}-{entity.description.key}",
                    entity,
                    updater,
                )
            ]
        )

    for switch in updater.switches.values():
        add_switch(switch)

    updater.new_switch_callback = async_dispatcher_connect(
        hass, SIGNAL_NEW_SWITCH, add_switch
    )


# pylint: disable=too-many-ancestors
class LedFxSwitch(LedFxEntity, SwitchEntity, RestoreEntity):
    """LedFx switch entry."""

    _type: ActionType

    def __init__(
        self,
        unique_id: str,
        entity: LedFxEntityDescription,
        updater: LedFxUpdater,
    ) -> None:
        """Initialize switch.

        :param unique_id: str: Unique ID
        :param entity: LedFxEntityDescription object
        :param updater: LedFxUpdater: Luci updater object
        """

        LedFxEntity.__init__(
            self, unique_id, entity.description, updater, ENTITY_ID_FORMAT
        )

        self._type = entity.type
        self._attr_device_info = entity.device_info
        self._attr_available: bool = True

        if entity.type == ActionType.PLAYLIST:
            # Play/pause of the running playlist, on the LedFx device itself.
            self.entity_id = generate_entity_id(
                ENTITY_ID_FORMAT, entity.description.key
            )
            self._attr_is_on, self._attr_available = self._playlist_state()

            return

        self._attr_device_code = entity.device_code

        self.entity_id = generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{entity.device_code}_{entity.description.key}",
        )

        if entity.type == ActionType.OUTPUT:
            # Whether LedFx sends this area's effect to its LEDs.
            self._attr_is_on, self._attr_available = self._output_state()
            self._attr_extra_state_attributes = self._output_attributes()

            return

        self._attr_is_on = bool(
            updater.data.get(
                f"{entity.device_code}_{ATTR_LIGHT_EFFECT_CONFIG}", {}
            ).get(entity.description.key, False)
        )

        self._attr_extra_state_attributes = {
            ATTR_DEVICE: self._attr_device_code,
            ATTR_FIELD_EFFECTS: entity.extra.get(ATTR_FIELD_EFFECTS, [])
            if entity.extra
            else [],
        }

        if entity.extra:
            self._attr_field_type = entity.extra.get(ATTR_FIELD_TYPE)

        self._attr_available = bool(
            updater.data.get(ATTR_STATE, False)
            and updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_STATE}")
            and updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_EFFECT}")
            in self._attr_extra_state_attributes[ATTR_FIELD_EFFECTS]
        )

        if entity.description.key in SWITCH_ICONS:
            self._attr_icon = SWITCH_ICONS[entity.description.key]

    def _playlist_state(self) -> tuple[bool, bool]:
        """Playlist switch state: on while playing; available while a playlist
        is running (playing or paused).

        :return tuple[bool, bool]: is_on, is_available
        """

        return bool(self._updater.data.get(ATTR_PLAYLIST_PLAYING)), bool(
            self._updater.data.get(ATTR_STATE, False)
            and self._updater.data.get(ATTR_PLAYLIST_ACTIVE)
        )

    def _output_state(self) -> tuple[bool, bool]:
        """Output switch state: see LedFxUpdater._add_output_entity. Unavailable
        while LedFx is unreachable or the virtual is gone.

        :return tuple[bool, bool]: is_on, is_available
        """

        is_on: bool | None = self._updater.data.get(
            f"{self._attr_device_code}_{ATTR_OUTPUT}"
        )

        return bool(is_on), bool(
            self._updater.data.get(ATTR_STATE, False) and is_on is not None
        )

    def _output_attributes(self) -> dict | None:
        """A slice's Output attributes: the max_brightness that on puts back.

        :return dict | None: Attributes
        """

        code: str = self._attr_device_code

        if not self._updater.data.get(f"{code}_{ATTR_OUTPUT}_slice"):
            return None

        return {
            ATTR_ON_MAX_BRIGHTNESS: self._updater.output_brightness.get(code, 1.0)
        }

    async def async_added_to_hass(self) -> None:
        """Restore a slice's remembered brightness after a restart or reload."""

        await super().async_added_to_hass()

        code: str | None = self._attr_device_code

        if (
            self._type != ActionType.OUTPUT
            or code in self._updater.output_brightness
            or (last := await self.async_get_last_state()) is None
        ):
            return

        try:
            value = float(last.attributes.get(ATTR_ON_MAX_BRIGHTNESS))
        except (TypeError, ValueError):
            return

        if 0 < value <= 1:
            self._updater.output_brightness[code] = value
            self._attr_extra_state_attributes = self._output_attributes()
            self.async_write_ha_state()

    def _handle_coordinator_update(self) -> None:
        """Update state."""

        if self._type in (ActionType.PLAYLIST, ActionType.OUTPUT):
            is_on, is_available = (
                self._playlist_state()
                if self._type == ActionType.PLAYLIST
                else self._output_state()
            )
            current: dict | None = getattr(self, "_attr_extra_state_attributes", None)
            attributes: dict | None = (
                self._output_attributes()
                if self._type == ActionType.OUTPUT
                else current
            )

            if (
                self._attr_is_on == is_on
                and self._attr_available == is_available
                and current == attributes
            ):
                return

            self._attr_is_on = is_on
            self._attr_available = is_available
            self._attr_extra_state_attributes = attributes

            self.async_write_ha_state()

            return

        is_on: bool = bool(
            self._updater.data.get(
                f"{self._attr_device_code}_{ATTR_LIGHT_EFFECT_CONFIG}", {}
            ).get(self.entity_description.key, False)
        )

        is_available: bool = bool(
            self._updater.data.get(ATTR_STATE, False)
            and self._updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_STATE}")
            and self._updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_EFFECT}")
            in self._attr_extra_state_attributes[ATTR_FIELD_EFFECTS]
        )

        if self._attr_is_on == is_on and self._attr_available == is_available:
            return

        self._attr_available = is_available
        self._attr_is_on = is_on

        self.async_write_ha_state()

    async def _playlist_toggle(self, state: bool) -> None:
        """Resume (on) or pause (off) the running playlist.

        :param state: bool: State
        """

        try:
            await self._updater.client.playlist_action("resume" if state else "pause")
        except LedFxError as _e:
            _LOGGER.debug("Playlist pause/resume error: %r", _e)

            return

        self._updater.data[ATTR_PLAYLIST_PLAYING] = state
        self._attr_is_on = state
        self.async_write_ha_state()

        await self._updater.async_request_refresh()

    async def _output_toggle(self, state: bool) -> None:
        """Send the area's effect to its LEDs (on) or stop it (off).

        A whole device stops sending (preview_only), so the device can show its
        own effects again. A slice of a shared device keeps sending, black
        (max_brightness 0): see LedFxUpdater._add_output_entity. A Govee light's
        virtual moves to a dummy device: see _govee_output.

        :param state: bool: State
        """

        code: str = self._attr_device_code
        is_slice: bool = bool(self._updater.data.get(f"{code}_{ATTR_OUTPUT}_slice"))
        cached: dict = self._updater.data.get(f"{code}_{ATTR_LIGHT_CONFIG}", {})
        config: dict = {ATTR_PREVIEW_ONLY: not state}
        govee: tuple[str, int] | None = self._updater.data.get(
            f"{code}_{ATTR_OUTPUT}_govee"
        )

        if govee:
            config = {ATTR_PREVIEW_ONLY: False}

        if is_slice:
            current: float = float(cached.get(ATTR_MAX_BRIGHTNESS, 1))
            config = {ATTR_PREVIEW_ONLY: False}

            if not state:
                if current > 0:
                    self._updater.output_brightness[code] = current

                config[ATTR_MAX_BRIGHTNESS] = 0
            elif current <= 0:
                # Only a slice at 0 needs its brightness back; one already
                # above 0 keeps the value it has.
                config[ATTR_MAX_BRIGHTNESS] = self._updater.output_brightness.get(
                    code, 1.0
                )

        try:
            if govee:
                if state and self._updater.data.get(f"{code}_{ATTR_OUTPUT}"):
                    # On while already on: restart the streaming mode, which a
                    # light that was switched off and on again has left.
                    await self._govee_output(code, *govee, False)

                await self._govee_output(code, *govee, state)

            if not govee or cached.get(ATTR_PREVIEW_ONLY):
                await self._updater.client.update_virtual_config(code, config)
        except LedFxError as _e:
            raise HomeAssistantError(
                f"LedFx did not turn {self.name} {'on' if state else 'off'}"
            ) from _e

        if not state and not is_slice and not govee:
            # A preview-only virtual stops writing to its device, but a device
            # shared by several virtuals keeps sending the last frame this one
            # wrote. Blank it once; with preview_only set, nothing overwrites it.
            try:
                await self._updater.client.force_color(
                    self._attr_device_code, "#000000"
                )
            except LedFxError as _e:
                _LOGGER.warning("Could not blank %s: %r", self._attr_device_code, _e)

        # Keep the cached virtual config in step until the next poll.
        cached.update(config)
        self._updater.data[f"{self._attr_device_code}_{ATTR_OUTPUT}"] = state
        self._attr_is_on = state
        self._attr_extra_state_attributes = self._output_attributes()

        self.async_write_ha_state()

    async def _govee_output(
        self, code: str, device: str, pixels: int, state: bool
    ) -> None:
        """Point a Govee light's virtual at the light (on) or at a dummy (off).

        LedFx puts the light in streaming mode when a virtual starts using its
        device and ends the mode when none does. In that mode the light ignores
        other colours and, with no frames coming, stays dark for about a minute,
        so preview_only can't hand it back. The virtual keeps running on the
        dummy, so a scene or playlist change doesn't touch the light either.

        :param code: str: Virtual id
        :param device: str: The light's device id
        :param pixels: int: Pixel count
        :param state: bool: State
        """

        client = self._updater.client
        target: str = device

        if not state:
            target = f"{code}{OUTPUT_OFF_SUFFIX}"

            if target not in (await client.devices()).get("devices", {}):
                await client.add_device(
                    "dummy", {"name": target, "pixel_count": pixels}
                )

        await client.update_virtual_segments(code, [[target, 0, pixels - 1, False]])

    async def _device_toggle(self, state: bool) -> None:
        """Device input

        :param state: bool: State
        """

        await self.async_update_effect(self.entity_description.key, state)

    async def async_turn_on(self, **kwargs: Any) -> None:
        """Set turn on

        :param **kwargs: Any
        """

        if self._type == ActionType.PLAYLIST:
            await self._playlist_toggle(True)

            return

        if self._type == ActionType.OUTPUT:
            await self._output_toggle(True)

            return

        if action := getattr(self, f"_{ActionType.DEVICE}_toggle"):
            await action(True)

            self._attr_is_on = True

            self.async_write_ha_state()

    async def async_turn_off(self, **kwargs: Any) -> None:
        """Set turn off

        :param **kwargs: Any
        """

        if self._type == ActionType.PLAYLIST:
            await self._playlist_toggle(False)

            return

        if self._type == ActionType.OUTPUT:
            await self._output_toggle(False)

            return

        if action := getattr(self, f"_{ActionType.DEVICE}_toggle"):
            await action(False)

            self._attr_is_on = False

            self.async_write_ha_state()
