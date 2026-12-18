"""Button platform for SWISSINNO BLE traps."""

import logging

from homeassistant.components.bluetooth import BluetoothServiceInfoBleak
from homeassistant.components.button import ButtonEntity
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo

from .advertisements import async_subscribe_advertisements
from .const import (
    DATA_IDENTITY,
    DOMAIN,
    MANUFACTURER_ID,
    entity_unique_id,
    legacy_unique_ids,
    normalized_address,
)
from .decoder import decode_frame, supports_remote_reset
from .reset import async_reset_trap

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
):
    """Set up Reset Trap buttons."""
    _LOGGER.info("SWISSINNO BLE: Setting up Reset Trap buttons")

    buttons: dict[str, tuple[SwissinnoResetButton, float]] = {}
    entity_registry = er.async_get(hass)

    @callback
    def detection_callback(service_info: BluetoothServiceInfoBleak):
        payload = service_info.manufacturer_data[MANUFACTURER_ID]
        frame = decode_frame(payload)
        if frame is None or not supports_remote_reset(payload):
            return

        address = service_info.address
        trap_id = hass.data[DOMAIN][DATA_IDENTITY].resolve(
            frame.trap_id, normalized_address(address)
        )
        if trap_id is None:
            return
        existing = buttons.get(trap_id)
        if existing is not None and service_info.time < existing[1]:
            return

        # Versions before 1.0.16 used changing advertisement bytes in the
        # reset button unique ID. Migrate the currently discoverable ID.
        unique_id = entity_unique_id(trap_id, "reset")
        if not entity_registry.async_get_entity_id("button", DOMAIN, unique_id):
            for legacy_unique_id in legacy_unique_ids(
                frame.legacy_trap_ids, "reset"
            ):
                legacy_entity_id = entity_registry.async_get_entity_id(
                    "button", DOMAIN, legacy_unique_id
                )
                if legacy_entity_id:
                    entity_registry.async_update_entity(
                        legacy_entity_id, new_unique_id=unique_id
                    )
                    break

        if existing is not None:
            button, _ = existing
            button.address = address
            buttons[trap_id] = (button, service_info.time)
            return

        _LOGGER.info(
            "SWISSINNO BLE: Adding Reset Trap button for %s (%s)",
            trap_id,
            address,
        )

        button = SwissinnoResetButton(
            hass, address, trap_id, frame.model
        )
        buttons[trap_id] = (button, service_info.time)

        async_add_entities([button])

    async_subscribe_advertisements(
        hass, entry, detection_callback, connectable=True
    )


class SwissinnoResetButton(ButtonEntity):
    """Button to reset a SWISSINNO trap."""

    _attr_has_entity_name = True
    _attr_translation_key = "reset_trap"

    def __init__(
        self, hass: HomeAssistant, address: str, trap_id: str, model: str
    ):
        self._hass = hass
        self._address = address
        self._trap_id = trap_id

        self._attr_unique_id = entity_unique_id(trap_id, "reset")
        self._attr_icon = "mdi:restart"

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, trap_id)},
            name=f"SWISSINNO Trap {trap_id}",
            manufacturer="SWISSINNO",
            model=model,
        )

    @property
    def address(self) -> str:
        return self._address

    @address.setter
    def address(self, address: str) -> None:
        self._address = address

    async def async_press(self) -> None:
        await async_reset_trap(self._hass, self._address)
