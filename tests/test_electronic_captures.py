"""Regression coverage for observed Electronic SuperCat advertisements."""

import importlib.util
import sys
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path


COMPONENT_DIR = Path(__file__).parents[1] / "custom_components" / "swissinno_ble"


def load_module(name):
    """Load protocol logic without importing Home Assistant."""
    spec = importlib.util.spec_from_file_location(
        f"swissinno_capture_{name}", COMPONENT_DIR / f"{name}.py"
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


battery = load_module("battery")
coordinator = load_module("coordinator")
decoder = load_module("decoder")

# Observed frames from #29 (December warning). Only the warning frame was
# paired with the app's low-battery message; that is not a general bit mapping.
COVERED_PRE_RESTART = "40 00 21 00 07 00 02 C8 01 01"
COVERED_STARTUP = "00 00 21 00 07 00 02 00 01 00"
COVERED_APP_LOW_BATTERY = "60 00 21 00 07 00 02 C2 01 00"

# Observed normal, caught and reactivation frames from #31. The app reported
# four triggers and self-reactivation, not a catch count.
TENT_READY = "10 00 68 07 07 00 02 E3 04 00"
TENT_CAUGHT = "00 00 68 07 07 00 02 E3 04 01"
TENT_REACTIVATION = (
    "10 00 68 07 07 00 02 DB 04 02",
    "00 00 68 07 07 00 02 DB 04 03",
    "44 00 68 07 07 00 02 DB 04 04",
)


def decode(payload):
    return decoder.decode_frame(bytes.fromhex(payload))


class ElectronicCaptureTests(unittest.TestCase):
    def setUp(self):
        self.started = datetime(2026, 12, 4, 17, tzinfo=UTC)
        self.observed = []
        self.saved = []
        self.history = coordinator.TrapObservationCoordinator(
            save_trigger_history=self.saved.append
        )
        self.listen()

    def listen(self):
        self.history.register_listener(
            lambda _trap_id, observation: self.observed.append(observation)
        )

    def observe(self, payload, offset):
        frame = decode(payload)
        self.assertIsNotNone(frame)
        self.history.update(
            frame.trap_id,
            coordinator.TrapObservation(
                rssi=-84,
                battery_v=frame.battery_volts,
                legacy_trap_ids=frame.legacy_trap_ids,
                model=frame.model,
                last_seen=self.started + timedelta(seconds=offset),
            ),
            is_tripped=frame.is_tripped,
        )

    def test_alarm_decoding_for_observed_pre_trigger_and_caught_frames(self):
        for payload, expected in (
            (TENT_READY, False),
            ("0D 00 68 07 07 00 02 E3 04 00", False),
            (COVERED_PRE_RESTART, True),
            (TENT_CAUGHT, True),
        ):
            with self.subTest(payload=payload):
                self.assertIs(decode(payload).is_tripped, expected)

    def test_alarm_decoding_with_synthetic_leading_byte(self):
        # Derived from TENT_READY, not an observed 0x40/Ready frame.
        self.assertIs(decode("40" + TENT_READY[2:]).is_tripped, False)

    def test_startup_battery_sample_is_rejected(self):
        startup = decode(COVERED_STARTUP)
        warning = decode(COVERED_APP_LOW_BATTERY)
        stabilizer = battery.BatteryStabilizer()
        self.assertEqual(startup.battery_raw, 0)
        self.assertEqual(warning.battery_raw, 0xC2)
        self.assertEqual(warning.battery_volts, 4.56)  # Estimated, not measured.
        # Synthetic ordering checks that zero discards a pending sample.
        self.assertIsNone(stabilizer.update(warning.battery_volts))
        self.assertIsNone(stabilizer.update(startup.battery_volts))
        self.assertIsNone(stabilizer.update(startup.battery_volts))
        self.assertIsNone(stabilizer.update(warning.battery_volts))
        self.assertEqual(stabilizer.update(warning.battery_volts), 4.56)

    def test_restart_and_repeated_app_warning_do_not_create_triggers(self):
        # Neither frame is a catch; do not require the current Ready label.
        for payload in (COVERED_STARTUP, COVERED_APP_LOW_BATTERY):
            with self.subTest(payload=payload):
                self.assertIsNot(decode(payload).is_tripped, True)
        sequence = (
            COVERED_PRE_RESTART,
            COVERED_STARTUP,
            COVERED_APP_LOW_BATTERY,
            COVERED_APP_LOW_BATTERY,
        )
        for offset, payload in enumerate(sequence):
            self.observe(payload, offset)
        self.assertEqual(
            [item.trigger_count for item in self.observed], [0, 0, 0, 0]
        )
        self.assertIsNone(self.observed[-1].last_triggered)
        self.assertEqual(self.saved, [])

    def test_repeated_catch_and_later_reactivation_do_not_add_triggers(self):
        # Compose two reported traces; this is not a continuous capture.
        sequence = (TENT_READY, TENT_CAUGHT, TENT_CAUGHT, *TENT_REACTIVATION)
        for offset, payload in enumerate(sequence):
            self.observe(payload, offset)
        for status, payload in enumerate(TENT_REACTIVATION, start=2):
            with self.subTest(payload=payload):
                frame = decode(payload)
                self.assertEqual(frame.status, status)
                self.assertIsNot(frame.is_tripped, True)
        self.assertEqual(
            [item.trigger_count for item in self.observed], [0, 1, 1, 1, 1, 1]
        )
        self.assertEqual(
            self.observed[-1].last_triggered, self.observed[1].last_seen
        )
        self.assertEqual(len(self.saved), 1)

    def test_first_caught_frame_after_restore_is_not_counted(self):
        previous_trigger = self.started - timedelta(days=1)
        self.history = coordinator.TrapObservationCoordinator(
            coordinator.trigger_history_from_storage(
                {
                    "68070700": {
                        "last_triggered": previous_trigger.isoformat(),
                        "trigger_count": 4,
                    }
                }
            ),
            self.saved.append,
        )
        self.observe(TENT_CAUGHT, 0)
        # A late listener gets the latest observation without adding a catch.
        self.listen()
        self.assertEqual(len(self.observed), 1)
        self.assertEqual(self.observed[0].trigger_count, 4)
        self.assertEqual(self.observed[0].last_triggered, previous_trigger)
        self.assertEqual(self.saved, [])
