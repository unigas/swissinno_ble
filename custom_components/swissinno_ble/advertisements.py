"""Read fresh SWISSINNO advertisements without evicting Bluetooth devices."""

from collections.abc import Callable
from datetime import datetime, timedelta
from time import monotonic

from homeassistant.components.bluetooth import (
    BluetoothScanningMode,
    BluetoothServiceInfoBleak,
    async_discovered_service_info,
    async_register_callback,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.event import async_track_time_interval

from .const import (
    ADVERTISEMENT_MATCHER,
    CONNECTABLE_ADVERTISEMENT_MATCHER,
    MANUFACTURER_ID,
)
from .freshness import is_fresh_advertisement

_ADVERTISEMENT_REFRESH_INTERVAL = timedelta(seconds=5)


def async_subscribe_advertisements(
    hass: HomeAssistant,
    entry: ConfigEntry,
    receive: Callable[[BluetoothServiceInfoBleak], None],
    *,
    connectable: bool,
) -> None:
    """Deliver changes immediately and sample repeat packets from BLE history."""
    accept_after = monotonic()
    last_processed: dict[str, tuple[float, bytes]] = {}
    matcher = (
        CONNECTABLE_ADVERTISEMENT_MATCHER if connectable else ADVERTISEMENT_MATCHER
    )

    @callback
    def process(
        service_info: BluetoothServiceInfoBleak, _change=None, *, from_history=False
    ) -> None:
        payload = service_info.manufacturer_data.get(MANUFACTURER_ID)
        if payload is None:
            return
        if not is_fresh_advertisement(service_info.time, accept_after):
            return
        address = service_info.address
        if (previous := last_processed.get(address)) is not None:
            previous_time, previous_payload = previous
            if service_info.time < previous_time:
                return
            # A coarse receive clock can give distinct change callbacks the
            # same timestamp. A history read needs a newer timestamp.
            if service_info.time == previous_time and (
                from_history or payload == previous_payload
            ):
                return
        last_processed[address] = (service_info.time, payload)
        receive(service_info)

    @callback
    def refresh(_now: datetime) -> None:
        # Home Assistant updates its history even when it suppresses the
        # callback for identical data. Keep that history intact for GATT lookup.
        visible_addresses: set[str] = set()
        for service_info in async_discovered_service_info(
            hass, connectable=connectable
        ):
            if MANUFACTURER_ID in service_info.manufacturer_data:
                visible_addresses.add(service_info.address)
                process(service_info, from_history=True)
        for address in last_processed.keys() - visible_addresses:
            del last_processed[address]

    entry.async_on_unload(
        async_register_callback(hass, process, matcher, BluetoothScanningMode.PASSIVE)
    )
    entry.async_on_unload(
        async_track_time_interval(hass, refresh, _ADVERTISEMENT_REFRESH_INTERVAL)
    )
