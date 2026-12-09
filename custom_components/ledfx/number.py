"""Number component."""

from __future__ import annotations

import logging

from homeassistant.components.number import ENTITY_ID_FORMAT, NumberEntity, NumberMode
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import (
    ATTR_DEVICE,
    ATTR_FIELD_EFFECTS,
    ATTR_FIELD_TYPE,
    ATTR_GLOBAL_BRIGHTNESS,
    ATTR_LIGHT_EFFECT,
    ATTR_LIGHT_EFFECT_CONFIG,
    ATTR_LIGHT_STATE,
    ATTR_STATE,
    NUMBER_ICONS,
    SIGNAL_NEW_NUMBER,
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
    def add_number(entity: LedFxEntityDescription) -> None:
        """Add number.

        :param entity: LedFxEntityDescription: Sensor object
        """

        async_add_entities(
            [
                LedFxNumber(
                    f"{config_entry.entry_id}-{entity.description.key}"
                    if entity.type == ActionType.GLOBAL_BRIGHTNESS
                    else f"{config_entry.entry_id}-{entity.device_code}-{entity.description.key}",
                    entity,
                    updater,
                )
            ]
        )

    for number in updater.numbers.values():
        add_number(number)

    updater.new_number_callback = async_dispatcher_connect(
        hass, SIGNAL_NEW_NUMBER, add_number
    )


class LedFxNumber(LedFxEntity, NumberEntity):
    """LedFx number entry."""

    _type: ActionType

    def __init__(
        self,
        unique_id: str,
        entity: LedFxEntityDescription,
        updater: LedFxUpdater,
    ) -> None:
        """Initialize number.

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
        self._attr_mode = NumberMode.SLIDER

        if entity.type == ActionType.GLOBAL_BRIGHTNESS:
            # LedFx-wide brightness, on the LedFx device itself.
            self.entity_id = generate_entity_id(ENTITY_ID_FORMAT, "brightness")
            self._attr_native_value, self._attr_available = (
                self._global_brightness_state()
            )

            return

        self._attr_device_code = entity.device_code

        self.entity_id = generate_entity_id(
            ENTITY_ID_FORMAT,
            f"{entity.device_code}_{entity.description.key}",
        )

        self._attr_native_value = updater.data.get(
            f"{entity.device_code}_{ATTR_LIGHT_EFFECT_CONFIG}", {}
        ).get(entity.description.key)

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

        if entity.description.key in NUMBER_ICONS:
            self._attr_icon = NUMBER_ICONS[entity.description.key]

    def _global_brightness_state(self) -> tuple[int | None, bool]:
        """Global brightness as a percentage, and whether LedFx reports it.

        :return tuple[int | None, bool]: value, is_available
        """

        value: float | None = self._updater.data.get(ATTR_GLOBAL_BRIGHTNESS)

        return (
            None if value is None else round(value * 100),
            bool(self._updater.data.get(ATTR_STATE, False) and value is not None),
        )

    def _handle_coordinator_update(self) -> None:
        """Update state."""

        if self._type == ActionType.GLOBAL_BRIGHTNESS:
            value, is_available = self._global_brightness_state()

            if (
                self._attr_native_value == value
                and self._attr_available == is_available
            ):
                return

            self._attr_native_value = value
            self._attr_available = is_available

            self.async_write_ha_state()

            return

        value: float | int = self._updater.data.get(
            f"{self._attr_device_code}_{ATTR_LIGHT_EFFECT_CONFIG}", {}
        ).get(self.entity_description.key)

        is_available: bool = bool(
            self._updater.data.get(ATTR_STATE, False)
            and self._updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_STATE}")
            and self._updater.data.get(f"{self._attr_device_code}_{ATTR_LIGHT_EFFECT}")
            in self._attr_extra_state_attributes[ATTR_FIELD_EFFECTS]
        )

        if self._attr_native_value == value and self._attr_available == is_available:
            return

        self._attr_available = is_available
        self._attr_native_value = value

        self.async_write_ha_state()

    async def _device_set_native_value(self, value: float) -> None:
        """Device input

        :param value: float: Value
        """

        await self.async_update_effect(self.entity_description.key, value)

    async def async_set_native_value(self, value: float) -> None:
        """Set native value

        :param  value: float: Value
        """

        if self._type == ActionType.GLOBAL_BRIGHTNESS:
            brightness: float = round(value / 100, 2)

            try:
                await self._updater.client.update_config(
                    {ATTR_GLOBAL_BRIGHTNESS: brightness}
                )
            except LedFxError as _e:
                raise HomeAssistantError("LedFx did not change its brightness") from _e

            self._updater.data[ATTR_GLOBAL_BRIGHTNESS] = brightness
            self._attr_native_value = round(value)

            self.async_write_ha_state()

            return

        if action := getattr(self, f"_{ActionType.DEVICE}_set_native_value"):
            await action(value)

            self._attr_native_value = value

            self.async_write_ha_state()
