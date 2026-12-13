"""Exercise trap discovery and reset with Home Assistant's BLE history model."""

import importlib
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import ModuleType, SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

ADDRESS = "C1:05:F4:E9:9B:93"
PAYLOAD = bytes.fromhex("001e4c0f010001d20100")
CAUGHT_PAYLOAD = b"\x01" + PAYLOAD[1:]
ELECTRONIC_PAYLOAD = bytes.fromhex("10006807070002e30400")
PACKAGE = "swissinno_advertisement_test"


class BluetoothHistory:
    def __init__(self):
        self.all = {}
        self.connectable = {}
        self.callbacks = []
        self.unavailable_callbacks = {}

    def register(self, _hass, callback, matcher, _mode):
        registration = (callback, matcher["connectable"])
        self.callbacks.append(registration)
        for info in list(self.history(matcher["connectable"]).values()):
            callback(info, None)
        return lambda: self.callbacks.remove(registration)

    def history(self, connectable):
        return self.connectable if connectable else self.all

    def clear(self, _hass, address):
        self.all.pop(address, None)
        self.connectable.pop(address, None)

    def track_unavailable(self, _hass, callback, address, connectable):
        self.unavailable_callbacks[address, connectable] = callback
        return lambda: self.unavailable_callbacks.pop((address, connectable))

    def expire(self, address):
        self.connectable.pop(address, None)
        info = self.all.pop(address)
        self.unavailable_callbacks[address, False](info)
        return info

    def receive(self, info, *, selected=True):
        previous = self.all.get(info.address)
        had_connectable = info.address in self.connectable
        if info.connectable:
            self.connectable[info.address] = info
        if not selected:
            return
        self.all[info.address] = info
        if (
            previous is None
            or previous.manufacturer_data != info.manufacturer_data
            or (info.connectable and not had_connectable)
        ):
            for callback, connectable in self.callbacks:
                if not connectable or info.connectable:
                    callback(info, None)


class AdvertisementHistoryTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.clock = 100.0
        self.epoch = datetime(2026, 1, 1, tzinfo=UTC)
        self.history = BluetoothHistory()
        self.timers = []
        self.unloads = []
        self.binary_entities = []
        self.buttons = []
        self.observations = []
        self.characteristic = SimpleNamespace(properties=["write"])
        self.client = SimpleNamespace(
            services=SimpleNamespace(
                get_characteristic=Mock(return_value=self.characteristic)
            ),
            write_gatt_char=AsyncMock(),
            disconnect=AsyncMock(),
        )
        self.establish_connection = AsyncMock(return_value=self.client)
        self.device = SimpleNamespace(name="Trap")
        modules = {}
        for name in (
            PACKAGE,
            "homeassistant",
            "homeassistant.components",
            "homeassistant.components.bluetooth",
            "homeassistant.components.binary_sensor",
            "homeassistant.components.button",
            "homeassistant.config_entries",
            "homeassistant.core",
            "homeassistant.helpers",
            "homeassistant.helpers.entity",
            "homeassistant.helpers.entity_registry",
            "homeassistant.helpers.event",
            "bleak_retry_connector",
        ):
            modules[name] = ModuleType(name)
        modules[PACKAGE].__path__ = [
            str(Path(__file__).parents[1] / "custom_components" / "swissinno_ble")
        ]
        bluetooth = modules["homeassistant.components.bluetooth"]
        modules["homeassistant.components"].bluetooth = bluetooth
        bluetooth.BluetoothScanningMode = SimpleNamespace(PASSIVE=object())
        bluetooth.BluetoothServiceInfoBleak = SimpleNamespace
        bluetooth.async_register_callback = self.history.register
        bluetooth.async_clear_advertisement_history = self.history.clear
        bluetooth.async_discovered_service_info = lambda _hass, connectable: (
            self.history.history(connectable).values()
        )
        bluetooth.async_ble_device_from_address = self.lookup_device
        bluetooth.async_track_unavailable = self.history.track_unavailable
        modules[
            "homeassistant.components.binary_sensor"
        ].BinarySensorEntity = MockEntity
        modules["homeassistant.components.button"].ButtonEntity = MockEntity
        modules["homeassistant.config_entries"].ConfigEntry = object
        modules["homeassistant.core"].HomeAssistant = object
        modules["homeassistant.core"].callback = lambda function: function
        modules["homeassistant.helpers.entity"].DeviceInfo = SimpleNamespace
        registry = modules["homeassistant.helpers.entity_registry"]
        modules["homeassistant.helpers"].entity_registry = registry
        registry.async_get = Mock(
            return_value=Mock(async_get_entity_id=Mock(return_value=None))
        )
        modules[
            "homeassistant.helpers.event"
        ].async_track_time_interval = self.track_interval
        modules["bleak_retry_connector"].BleakClientWithServiceCache = object
        modules[
            "bleak_retry_connector"
        ].establish_connection = self.establish_connection
        self.enterContext(patch.dict(sys.modules, modules))

        self.binary = importlib.import_module(f"{PACKAGE}.binary_sensor")
        self.button = importlib.import_module(f"{PACKAGE}.button")
        advertisements = importlib.import_module(f"{PACKAGE}.advertisements")
        self.enterContext(patch.object(advertisements, "monotonic", lambda: self.clock))
        self.enterContext(patch.object(self.binary, "monotonic", lambda: self.clock))
        self.enterContext(
            patch.object(self.binary, "datetime", Mock(now=self.wall_time))
        )
        coordinator = self.binary.TrapObservationCoordinator()
        coordinator.register_listener(
            lambda _id, observation: self.observations.append(observation)
        )
        self.hass = SimpleNamespace(
            data={
                "swissinno_ble": {
                    "coordinator": coordinator,
                    "identity": self.binary.TrapIdentityMap({}, Mock()),
                }
            }
        )

    def lookup_device(self, _hass, address, connectable):
        info = self.history.history(connectable).get(address)
        return info.device if info is not None else None

    def track_interval(self, _hass, callback, _interval):
        self.assertEqual(_interval, timedelta(seconds=5))
        self.timers.append(callback)
        return lambda: self.timers.remove(callback)

    async def setup_platforms(self):
        entry = SimpleNamespace(async_on_unload=self.unloads.append)
        await self.binary.async_setup_entry(
            self.hass,
            entry,
            lambda entities, **kwargs: self.binary_entities.extend(entities),
        )
        await self.button.async_setup_entry(self.hass, entry, self.buttons.extend)

    def wall_time(self, _tz=UTC):
        return self.epoch + timedelta(seconds=self.clock)

    def receive(
        self,
        *,
        address=ADDRESS,
        time=None,
        rssi=-98,
        connectable=True,
        payload=PAYLOAD,
        selected=True,
        device=None,
    ):
        self.clock += 1
        self.history.receive(
            SimpleNamespace(
                address=address,
                device=device or self.device,
                manufacturer_data={3003: payload},
                time=self.clock if time is None else time,
                connectable=connectable,
                rssi=rssi,
            ),
            selected=selected,
        )

    def refresh(self):
        self.clock += 2
        for callback in self.timers:
            callback(self.wall_time())

    def unload(self):
        for callback in self.unloads:
            callback()
        self.unloads.clear()

    async def test_proxy_advertisement_leaves_device_available_for_reset(self):
        await self.setup_platforms()
        self.receive()

        self.assertEqual(len(self.buttons), 1)
        await self.buttons[0].async_press()
        self.establish_connection.assert_awaited_once_with(object, self.device, "Trap")
        self.client.write_gatt_char.assert_awaited_once_with(
            self.characteristic, b"\x00", response=True
        )
        self.client.disconnect.assert_awaited_once()

    async def test_identical_packet_after_reload_refreshes_diagnostics_and_button(self):
        self.receive(time=self.clock - 60)
        await self.setup_platforms()
        self.refresh()
        self.assertEqual(self.observations, [])
        self.assertEqual(self.buttons, [])
        self.assertIs(self.lookup_device(self.hass, ADDRESS, True), self.device)

        self.receive()
        self.refresh()
        self.assertEqual(len(self.buttons), 1)
        self.assertEqual(len(self.observations), 1)
        self.receive(rssi=-75)
        last_received = self.wall_time()
        self.refresh()
        self.refresh()
        first, second = self.observations
        self.assertEqual(second.rssi, -75)
        self.assertGreater(second.last_seen, first.last_seen)
        self.assertEqual(second.last_seen, last_received)

    async def test_nonconnectable_packets_update_sensors_without_creating_button(self):
        await self.setup_platforms()
        self.receive(connectable=False)
        self.receive(connectable=False, rssi=-72)
        self.refresh()
        self.assertEqual([obs.rssi for obs in self.observations], [-98, -72])
        self.assertEqual(self.buttons, [])

        self.unload()
        self.assertEqual(self.timers, [])
        self.assertEqual(self.history.callbacks, [])

    async def test_older_repeat_does_not_restore_previous_trap_address(self):
        await self.setup_platforms()
        self.receive()
        self.receive(rssi=-75)
        new_address = "C1:05:F4:E9:9B:94"
        self.receive(address=new_address, rssi=-65)
        self.refresh()

        self.assertEqual([obs.rssi for obs in self.observations], [-98, -65])
        self.assertEqual(len(self.binary_entities), 1)
        self.assertEqual(len(self.buttons), 1)
        self.assertEqual(self.buttons[0].address, new_address)

    async def test_same_timestamp_payload_change_is_immediate_and_counted_once(self):
        await self.setup_platforms()
        packet_time = self.clock + 1
        self.receive(time=packet_time)
        self.receive(time=packet_time, payload=CAUGHT_PAYLOAD)

        self.assertTrue(self.binary_entities[0].is_on)
        self.assertEqual([obs.trigger_count for obs in self.observations], [0, 1])
        triggered = self.observations[-1]
        self.assertEqual(triggered.last_triggered, triggered.last_seen)

        self.refresh()
        self.assertEqual(len(self.observations), 2)
        self.receive(payload=CAUGHT_PAYLOAD)
        self.refresh()
        self.assertEqual(self.observations[-1].trigger_count, 1)
        self.assertEqual(self.observations[-1].last_triggered, triggered.last_triggered)

    async def test_expired_history_does_not_restore_availability(self):
        await self.setup_platforms()
        self.receive()
        last_seen = self.observations[-1].last_seen
        self.refresh()
        # The final packet may have reached Home Assistant between polls.
        self.receive()
        expired = self.history.expire(ADDRESS)
        self.refresh()
        self.assertFalse(self.observations[-1].available)
        self.assertFalse(self.binary_entities[0]._attr_available)

        # A scanner can only restore availability with a newer observation.
        self.history.all[ADDRESS] = expired
        self.refresh()
        self.assertFalse(self.observations[-1].available)
        self.assertEqual(self.observations[-1].last_seen, last_seen)

        self.receive()
        self.refresh()
        self.assertTrue(self.observations[-1].available)
        self.assertGreater(self.observations[-1].last_seen, last_seen)

    async def test_history_rereads_do_not_confirm_battery_sample(self):
        await self.setup_platforms()
        battery = importlib.import_module(f"{PACKAGE}.battery").BatteryStabilizer()
        readings = []
        coordinator = self.hass.data["swissinno_ble"]["coordinator"]
        coordinator.register_listener(
            lambda _id, observation: readings.append(
                battery.update(observation.battery_v)
            )
        )
        packet_time = self.clock + 1
        self.receive(time=packet_time)
        self.refresh()
        self.receive(address="C1:05:F4:E9:9B:94", time=packet_time)
        self.refresh()
        self.assertEqual(readings, [None])
        self.receive()
        self.refresh()
        self.assertEqual(readings, [None, self.observations[-1].battery_v])
        self.assertIsNotNone(readings[-1])

    async def test_two_traps_use_selected_telemetry_and_connectable_proxy(self):
        await self.setup_platforms()
        second_address = "C1:05:F4:E9:9B:94"
        active_proxy = SimpleNamespace(name="Active proxy")
        self.receive(connectable=False, rssi=-40)
        self.receive(device=active_proxy, selected=False, rssi=-90)
        self.receive(address=second_address, payload=ELECTRONIC_PAYLOAD, rssi=-60)
        self.refresh()

        self.assertEqual([obs.rssi for obs in self.observations], [-40, -60])
        self.assertEqual(len(self.binary_entities), 2)
        self.assertEqual([button.address for button in self.buttons], [ADDRESS])
        await self.buttons[0].async_press()
        self.establish_connection.assert_awaited_once_with(
            object, active_proxy, "Active proxy"
        )

    async def test_reloads_do_not_accumulate_timers_or_replay_cached_observations(self):
        for _ in range(3):
            await self.setup_platforms()
            self.assertEqual(len(self.timers), 2)
            self.assertEqual(len(self.history.callbacks), 2)
            count = len(self.observations)
            self.refresh()
            self.assertEqual(len(self.observations), count)
            self.receive()
            self.refresh()
            self.assertEqual(len(self.observations), count + 1)
            self.unload()
            self.assertEqual(self.timers, [])
            self.assertEqual(self.history.callbacks, [])
            self.assertEqual(self.history.unavailable_callbacks, {})
            self.clock += 1


class MockEntity:
    def async_write_ha_state(self):
        pass
