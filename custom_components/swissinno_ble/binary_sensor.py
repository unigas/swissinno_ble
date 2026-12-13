import logging
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from time import monotonic

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.components.bluetooth import (
    BluetoothServiceInfoBleak,
    async_track_unavailable,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import DeviceInfo

from .advertisements import async_subscribe_advertisements
from .const import (
    DATA_COORDINATOR,
    DATA_IDENTITY,
    DOMAIN,
    MANUFACTURER_ID,
    entity_unique_id,
    legacy_unique_ids,
    normalized_address,
)
from .coordinator import TrapObservation, TrapObservationCoordinator
from .decoder import decode_frame
from .identity import TrapIdentityMap

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant, entry: ConfigEntry, async_add_entities
):
    """Set up SWISSINNO BLE binary sensors."""
    _LOGGER.info("SWISSINNO BLE: Registering Bluetooth scanner callback...")

    sensors: dict[str, SwissinnoTrapSensor] = {}
    entity_registry = er.async_get(hass)
    coordinator: TrapObservationCoordinator = hass.data[DOMAIN][DATA_COORDINATOR]
    identities: TrapIdentityMap = hass.data[DOMAIN][DATA_IDENTITY]
    tracked_advertisements: dict[str, tuple[str, float, bytes]] = {}
    expired_advertisements: dict[str, float] = {}
    cancel_trackers: dict[str, Callable[[], None]] = {}

    @callback
    def detection_callback(service_info: BluetoothServiceInfoBleak):
        """Handle BLE advertisements."""
        payload = service_info.manufacturer_data[MANUFACTURER_ID]
        frame = decode_frame(payload)
        if not frame:
            return

        trap_id = identities.resolve(
            frame.trap_id, normalized_address(service_info.address)
        )
        if trap_id is None:
            return
        if (expired_at := expired_advertisements.get(trap_id)) is not None:
            if service_info.time <= expired_at:
                return
            del expired_advertisements[trap_id]
        tracked = tracked_advertisements.get(trap_id)
        if tracked is not None:
            _, previous_time, previous_payload = tracked
            if service_info.time < previous_time or (
                service_info.time == previous_time and payload == previous_payload
            ):
                return
        tracked_advertisements[trap_id] = (
            service_info.address,
            service_info.time,
            payload,
        )
        rssi = service_info.rssi

        # Versions before 1.0.16 used manufacturer-data bytes in the unique ID.
        # Preserve the user's existing entity_id when the MAC-based identity is
        # not already registered. Existing duplicate entities are left alone so
        # Home Assistant configuration is never destructively rewritten.
        old_unique_ids = legacy_unique_ids(frame.legacy_trap_ids)
        unique_id = entity_unique_id(trap_id)
        if not entity_registry.async_get_entity_id(
            "binary_sensor", DOMAIN, unique_id
        ):
            for legacy_unique_id in old_unique_ids:
                legacy_entity_id = entity_registry.async_get_entity_id(
                    "binary_sensor", DOMAIN, legacy_unique_id
                )
                if legacy_entity_id:
                    entity_registry.async_update_entity(
                        legacy_entity_id, new_unique_id=unique_id
                    )
                    break

        _LOGGER.debug(
            "Trap %s (%s): status=0x%02X, tripped=%s, RSSI=%s dBm, "
            "battery=%s V, manufacturer_payload=%s",
            trap_id,
            frame.model,
            frame.status,
            frame.is_tripped,
            rssi,
            frame.battery_volts,
            payload.hex(" ").upper(),
        )

        if trap_id in sensors:
            sensors[trap_id].update_state(frame.is_tripped)
        else:
            entity = SwissinnoTrapSensor(
                trap_id, frame.is_tripped, frame.model
            )
            sensors[trap_id] = entity
            async_add_entities([entity], update_before_add=True)

        if tracked is None or tracked[0] != service_info.address:
            if cancel := cancel_trackers.pop(trap_id, None):
                cancel()

            @callback
            def unavailable_callback(expired_info, trap_id=trap_id):
                expired_advertisements[trap_id] = expired_info.time
                sensors[trap_id].set_unavailable()
                coordinator.set_unavailable(trap_id)

            cancel_trackers[trap_id] = async_track_unavailable(
                hass,
                unavailable_callback,
                service_info.address,
                connectable=False,
            )

        advertisement_age = max(0.0, monotonic() - service_info.time)
        # Cache before publishing so sensor setup can safely finish after the
        # synchronous Bluetooth history replay performed during registration.
        coordinator.update(
            trap_id,
            TrapObservation(
                rssi=rssi,
                battery_v=frame.battery_volts,
                legacy_trap_ids=frame.legacy_trap_ids,
                model=frame.model,
                last_seen=datetime.now(UTC) - timedelta(seconds=advertisement_age),
            ),
            is_tripped=frame.is_tripped,
        )

    async_subscribe_advertisements(
        hass, entry, detection_callback, connectable=False
    )

    @callback
    def cancel_unavailable_trackers() -> None:
        for cancel in cancel_trackers.values():
            cancel()
        cancel_trackers.clear()

    entry.async_on_unload(cancel_unavailable_trackers)

    _LOGGER.info("SWISSINNO BLE: Bluetooth scanner callback registered.")


class SwissinnoTrapSensor(BinarySensorEntity):
    """Representation of a SWISSINNO BLE trap."""

    _attr_has_entity_name = True
    _attr_icon = "mdi:rodent"
    _attr_translation_key = "trap_status"

    def __init__(self, trap_id: str, tripped: bool | None, model: str):
        self._trap_id = trap_id
        self._state = tripped
        self._attr_available = True

        self._attr_unique_id = entity_unique_id(trap_id)

        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, trap_id)},
            manufacturer="SWISSINNO",
            name=f"SWISSINNO Trap {trap_id}",
            model=model,
        )

    @property
    def is_on(self) -> bool | None:
        return self._state

    def update_state(self, tripped: bool | None):
        if self._attr_available and self._state == tripped:
            return
        self._state = tripped
        self._attr_available = True
        self.async_write_ha_state()

    @callback
    def set_unavailable(self) -> None:
        """Mark the trap unavailable when advertisements stop."""
        self._attr_available = False
        self.async_write_ha_state()
