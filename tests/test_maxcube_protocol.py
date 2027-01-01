"""Offline regression tests for the original MAX! Cube LAN transport."""

import base64
from datetime import datetime
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "custom_components" / "maxcube"))

from maxcube_api import commander
from maxcube_api.cube import (
    DAYS,
    MaxCube,
    decode_holiday_until,
    encode_holiday_until,
    get_programme,
    temp_and_time,
)
from maxcube_api.device import MAX_DEVICE_MODE_AUTOMATIC, MAX_DEVICE_MODE_BOOST
from maxcube_api.message import Message

HEAD = bytes.fromhex("ABCDEF")
WALL = bytes.fromhex("112233")
WINDOW = bytes.fromhex("010203")
NOW = datetime(2026, 12, 6, 10)
PROGRAMME = bytes.fromhex("4F20") * 91


def make_meta(*, standalone=False):
    devices = [
        (1, HEAD, b"HEAD000001", b"Head"),
        (3, WALL, b"WALL000001", b"Wall"),
        (4, WINDOW, b"WIND000001", b"Window"),
    ]
    if standalone:
        devices.pop(1)
    master = HEAD if standalone else WALL
    data = b"\x00\x00\x01\x01\x04Room" + master + bytes((len(devices),))
    for kind, address, serial, name in devices:
        data += bytes((kind,)) + address + serial + bytes((len(name),)) + name + b"\x01"
    return Message("M", "00,01," + base64.b64encode(data).decode())


def make_configuration(programme=PROGRAMME, *, offset=7, comfort=0x2A):
    data = bytearray(29)
    data[1:6] = HEAD + b"\x01\x01"
    data[6] = 0x11
    data[8:18] = b"HEAD000001"
    data[18:29] = bytes.fromhex("2A243C0A071803320CFF00")
    data[18] = comfort
    data[22] = offset
    data.extend(programme)
    data[0] = len(data) - 1
    return Message("C", HEAD.hex() + "," + base64.b64encode(data).decode())


def make_wall_configuration(*, offset=5):
    data = bytearray(22)
    data[1:6] = WALL + b"\x03\x01"
    data[6] = 0x10 if offset is None else 0x12
    data[8:18] = b"WALL000001"
    data[18:22] = bytes.fromhex("2A243C0A")
    data.extend(bytes.fromhex("5720") * 91)
    if offset is not None:
        data.extend((offset, 0x16, 0x23))
    data[0] = len(data) - 1
    return Message("C", WALL.hex() + "," + base64.b64encode(data).decode())


def make_status():
    data = b"\x0b" + HEAD + bytes.fromhex("091278282800D200")
    data += b"\x0c" + WALL + bytes.fromhex("0912180428000000DA")
    data += b"\x06" + WINDOW + bytes.fromhex("091202")
    return Message("L", base64.b64encode(data).decode())


class FakeBridge:
    """Respond to reads and record the commands sent by the real client."""

    def __init__(self, *, standalone=False):
        self.initial_messages = [
            Message("H", "CUBE000001,AAAAAA,0113,00000000,00000000,00,32"),
            make_meta(standalone=standalone),
            make_configuration(),
            make_wall_configuration(),
            make_status(),
        ]
        self.sent = []
        self.woken = []
        self.command_statuses = []
        self.connections = []
        self.duty_cycle = "01"
        self.free_slots = "31"

    def connect(self, host, port, timeout):
        bridge = self

        class Peer:
            def __init__(self):
                self.incoming = list(bridge.initial_messages)
                self.closed = False

            def recv(self, deadline):
                if not self.incoming:
                    raise TimeoutError("No reply")
                message = self.incoming.pop(0)
                if isinstance(message, Exception):
                    raise message
                return message

            def send(self, message):
                if message.cmd == "l":
                    self.incoming.append(make_status())
                if message.cmd == "z":
                    bridge.woken.append(message.arg)
                    self.incoming.append(Message("A", ""))
                if message.cmd == "s":
                    bridge.sent.append(base64.b64decode(message.arg))
                    status = bridge.command_statuses.pop(0) if bridge.command_statuses else "0"
                    if status is not None:
                        self.incoming.append(Message("S", f"{bridge.duty_cycle},{status},{bridge.free_slots}"))

            def close(self):
                self.closed = True

        peer = Peer()
        self.connections.append(peer)
        return peer


class MaxCubeTest(unittest.TestCase):
    def setUp(self):
        self.bridge = FakeBridge()
        self.enterContext(patch.object(commander, "Connection", self.bridge.connect))

    def test_silent_initial_connection_fails_and_closes(self):
        self.bridge.initial_messages.clear()
        with self.assertRaises(TimeoutError):
            MaxCube("fake")
        self.assertTrue(self.bridge.connections[0].closed)

    def test_short_lived_read_closes_connection(self):
        cube = MaxCube("fake", persistent=False)
        self.assertEqual(cube.firmware_version, "1.1.3")
        self.assertTrue(self.bridge.connections[0].closed)

    def test_radio_flags_and_temperature_measurements(self):
        cube = MaxCube("fake", now=lambda: NOW)
        head = cube.device_by_rf(HEAD.hex().upper())
        wall = cube.device_by_rf(WALL.hex().upper())
        window = cube.device_by_rf(WINDOW.hex().upper())
        self.assertEqual((head.valve_position, head.actual_temperature), (40, 21))
        self.assertEqual((head.panel_locked, head.link_error), (True, True))
        self.assertEqual(head.temperature_reported_at, NOW)
        self.assertEqual(wall.actual_temperature, 21.8)
        self.assertTrue(window.is_open)

    def test_missing_device_is_not_marked_reported(self):
        cube = MaxCube("fake")
        head = cube.device_by_rf(HEAD.hex().upper())
        cube.parse_l_message("")
        self.assertFalse(head.reported)

    def test_holiday_skips_window_and_combines_target_with_ending_time(self):
        cube = MaxCube("fake", now=lambda: NOW)
        head = cube.device_by_rf(HEAD.hex().upper())
        ending = datetime(2026, 12, 6, 15, 30)
        self.assertTrue(cube.set_temperature_mode(head, 19.5, 2, until=ending))
        self.assertEqual([frame[6:9] for frame in self.bridge.sent], [HEAD, WALL])
        self.assertEqual([frame[10:] for frame in self.bridge.sent], [bytes.fromhex("A7C61A1F")] * 2)
        self.assertEqual((cube.duty_cycle, cube.free_slots), (1, 49))

    def test_standalone_boost_tries_direct_mode_after_explicit_rejection(self):
        cube = MaxCube("fake")
        head = cube.device_by_rf(HEAD.hex().upper())
        head.target_temperature = 21.5
        cube.device_by_rf(WALL.hex().upper()).room_id = 2
        self.bridge.command_statuses = ["1", "0"]
        self.bridge.duty_cycle = "18"

        self.assertTrue(cube.set_mode(head, MAX_DEVICE_MODE_BOOST))
        self.assertEqual(self.bridge.sent, [
            bytes.fromhex("000040000000ABCDEF01EB"),
            bytes.fromhex("000040000000ABCDEF00C0"),
        ])

    def test_standalone_boost_does_not_retry_when_cube_has_no_slots(self):
        cube = MaxCube("fake")
        head = cube.device_by_rf(HEAD.hex().upper())
        cube.device_by_rf(WALL.hex().upper()).room_id = 2
        self.bridge.command_statuses = ["1"]
        self.bridge.free_slots = "00"

        self.assertFalse(cube.set_mode(head, MAX_DEVICE_MODE_BOOST))
        self.assertEqual(len(self.bridge.sent), 1)

    def test_standalone_auto_tries_room_command_after_explicit_rejection(self):
        bridge = FakeBridge(standalone=True)
        bridge.command_statuses = ["1", "0"]
        bridge.free_slots = "32"
        with patch.object(commander, "Connection", bridge.connect):
            cube = MaxCube("fake")
            head = cube.device_by_rf(HEAD.hex().upper())
            self.assertTrue(cube.set_mode(head, MAX_DEVICE_MODE_AUTOMATIC))

        self.assertEqual(bridge.sent, [
            bytes.fromhex("000040000000ABCDEF0100"),
            bytes.fromhex("000440000000ABCDEF0100"),
        ])

    def test_standalone_auto_only_retries_explicit_rejection_with_radio_capacity(self):
        cases = (("0", "32", "01"), ("1", "00", "01"), ("1", "32", "FF"), (None, "32", "01"))
        for reply, free_slots, duty_cycle in cases:
            with self.subTest(reply=reply, free_slots=free_slots, duty_cycle=duty_cycle):
                bridge = FakeBridge(standalone=True)
                bridge.command_statuses = [reply]
                bridge.free_slots = free_slots
                bridge.duty_cycle = duty_cycle
                with patch.object(commander, "Connection", bridge.connect):
                    cube = MaxCube("fake")
                    head = cube.device_by_rf(HEAD.hex().upper())
                    if reply is None:
                        with self.assertRaises(OSError):
                            cube.set_mode(head, MAX_DEVICE_MODE_AUTOMATIC)
                    else:
                        self.assertEqual(cube.set_mode(head, MAX_DEVICE_MODE_AUTOMATIC), reply == "0")
                self.assertEqual(bridge.sent, [bytes.fromhex("000040000000ABCDEF0100")])

    def test_auto_does_not_try_group_command_for_multiple_thermostats(self):
        cube = MaxCube("fake")
        self.bridge.command_statuses = ["1"]
        head = cube.device_by_rf(HEAD.hex().upper())
        self.assertFalse(cube.set_mode(head, MAX_DEVICE_MODE_AUTOMATIC))
        self.assertEqual(self.bridge.sent, [bytes.fromhex("000040000000ABCDEF0100")])

    def test_unanswered_radio_write_is_never_replayed(self):
        cube = MaxCube("fake")
        self.bridge.command_statuses = [None]
        with self.assertRaises(OSError):
            cube.set_temperature_mode(cube.devices[0], 19.5, 1)
        self.assertEqual(len(self.bridge.sent), 1)
        self.assertTrue(self.bridge.connections[0].closed)
        cube.update()
        self.assertEqual(len(self.bridge.connections), 2)

    def test_schedule_preserves_half_degrees_and_writes_one_seven_period_block(self):
        cube = MaxCube("fake")
        head = cube.devices[0]
        self.assertEqual(get_programme(PROGRAMME)["saturday"], [{"temp": 19.5, "until": "24:00"}])
        self.assertTrue(cube.set_programme(head, "monday", [
            {"temp": 18, "until": "06:00"}, {"temp": 21.5, "until": "24:00"}
        ]))
        first, = self.bridge.sent
        self.assertEqual(len(first), 25)
        self.assertEqual(first[10], DAYS.index("monday"))
        self.assertEqual(
            first[11:].hex().upper(),
            temp_and_time(18, "06:00") + temp_and_time(21.5, "24:00") * 6,
        )

    def test_schedule_reports_rejection_and_validates_before_writing(self):
        cube = MaxCube("fake")
        head = cube.devices[0]
        with self.assertRaises(ValueError):
            cube.set_programme(head, "tuesday", [{"temp": 18, "until": "06:00"}])
        self.assertFalse(self.bridge.sent)
        self.bridge.command_statuses = ["1"]
        self.assertFalse(cube.set_programme(head, "tuesday", [{"temp": 20, "until": "24:00"}]))
        self.assertEqual(len(self.bridge.sent), 1)

    def test_thirteen_periods_can_be_read_but_are_rejected_before_writing(self):
        periods = [{"temp": 19.5, "until": f"{hour:02}:00"} for hour in range(1, 13)]
        periods.append({"temp": 20, "until": "24:00"})
        words = "".join(temp_and_time(slot["temp"], slot["until"]) for slot in periods)
        self.assertEqual(get_programme(bytes.fromhex(words) * 7)["monday"], periods)

        cube = MaxCube("fake")
        for too_many in (periods[:7] + periods[-1:], periods):
            with self.assertRaisesRegex(ValueError, "1 to 7"):
                cube.set_programme(cube.devices[0], "monday", too_many)
        self.assertFalse(self.bridge.sent)
        self.assertTrue(cube.set_programme(cube.devices[0], "monday", periods[:6] + periods[-1:]))

    def test_room_programme_uses_the_master_group_and_original_continuation_bit(self):
        cube = MaxCube("fake")
        room = cube.room_by_id(1)
        thermostat, radiator = room.thermostats(cube.devices)
        self.assertEqual(thermostat.rf_address, WALL.hex().upper())
        self.assertEqual(radiator.rf_address, HEAD.hex().upper())
        periods = [{"temp": 19.5, "until": f"{hour:02}:00"} for hour in range(1, 8)]
        periods.append({"temp": 21.5, "until": "24:00"})

        cube.wake_room_for_configuration(room.id)
        self.assertTrue(cube.set_room_programme(room, thermostat, "monday", periods))

        self.assertEqual(self.bridge.woken, ["1E,G,01"])
        first, second = self.bridge.sent
        prefix = bytes.fromhex("000410000000") + WALL + b"\x01"
        self.assertEqual(first, prefix + b"\x02" + b"".join(
            bytes.fromhex(temp_and_time(point["temp"], point["until"])) for point in periods[:7]
        ))
        self.assertEqual(second, prefix + b"\x12" + bytes.fromhex("5720") * 6)

    def test_room_programme_sends_only_one_block_for_a_short_day(self):
        cube = MaxCube("fake")
        room = cube.room_by_id(1)
        room.master_rf_address = None
        radiator, _ = room.thermostats(cube.devices)
        self.assertTrue(cube.set_room_programme(
            room, radiator, "sunday", [{"temp": 19.5, "until": "24:00"}]
        ))
        self.assertEqual(self.bridge.sent, [
            bytes.fromhex("000410000000") + HEAD + b"\x01\x01" + bytes.fromhex("4F20") * 7
        ])

    def test_rejected_room_programme_does_not_send_the_second_block(self):
        cube = MaxCube("fake")
        room = cube.room_by_id(1)
        thermostat, _ = room.thermostats(cube.devices)
        periods = [{"temp": 19.5, "until": f"{hour:02}:00"} for hour in range(1, 8)]
        periods.append({"temp": 21.5, "until": "24:00"})
        self.bridge.command_statuses = ["1"]
        self.assertFalse(cube.set_room_programme(room, thermostat, "monday", periods))
        self.assertEqual(len(self.bridge.sent), 1)

    def test_room_temperatures_preserve_individual_offsets_and_other_fields(self):
        cube = MaxCube("fake")
        room = cube.room_by_id(1)
        thermostat, radiator = room.thermostats(cube.devices)
        self.assertTrue(cube.set_room_temperature_setting(room, "comfort_temperature", 22.5))
        wall_command, head_command = self.bridge.sent
        self.assertEqual(self.bridge.woken, ["1E,G,01"])
        for command, device in ((wall_command, thermostat), (head_command, radiator)):
            self.assertEqual(command[:6], bytes.fromhex("000011000000"))
            self.assertEqual(command[6:10], bytes.fromhex(device.rf_address) + b"\x01")
            self.assertEqual(command[10:], b"\x2D" + device.temperature_config[1:])

    def test_a_poll_without_configuration_does_not_confirm_a_cached_programme(self):
        cube = MaxCube("fake")
        head = cube.device_by_rf(HEAD.hex().upper())
        self.assertTrue(head.programme_reported)
        cube.update()
        self.assertFalse(head.programme_reported)
        self.assertEqual(head.programme["monday"], [{"temp": 19.5, "until": "24:00"}])
        cube.disconnect()
        cube.update()
        self.assertTrue(head.programme_reported)

    def test_full_radio_allowance_is_reported_as_one_hundred_percent(self):
        self.bridge.duty_cycle = "FF"
        self.bridge.free_slots = "00"
        self.bridge.command_statuses = ["1"]
        cube = MaxCube("fake")
        self.assertFalse(cube.set_programme(
            cube.devices[0], "monday", [{"temp": 21.5, "until": "24:00"}]
        ))
        self.assertEqual((cube.duty_cycle, cube.free_slots), (100, 0))

    def test_unavailable_hello_telemetry_does_not_hide_the_cube(self):
        self.bridge.initial_messages[0] = Message(
            "H", "CUBE000001,AAAAAA,0113,00000000,00000000,FF,unknown"
        )
        cube = MaxCube("fake")
        self.assertEqual(cube.serial, "CUBE000001")
        self.assertEqual((cube.duty_cycle, cube.free_slots), (None, None))
        self.assertEqual(len(cube.devices), 3)

    def test_boost_preserves_unrelated_valve_fields(self):
        cube = MaxCube("fake")
        self.assertTrue(cube.set_boost_configuration(cube.devices[0], 10, 80))
        self.assertEqual(self.bridge.sent[0].hex(), "000012000000abcdef01500cff00")

    def test_radiator_offset_preserves_fresh_comfort_and_other_settings(self):
        cube = MaxCube("fake")
        radiator = cube.device_by_rf(HEAD.hex().upper())
        self.assertEqual(radiator.settings["temperature_offset"], 0)
        # A separate controller changed comfort since the last read.
        self.bridge.initial_messages[2] = make_configuration(comfort=0x2B)
        self.assertTrue(cube.set_temperature_offset(radiator, -2))
        self.assertEqual(self.bridge.sent[0].hex(), "000011000000abcdef012b243c0a031803")
        self.assertEqual(radiator.settings["temperature_offset"], 0)
        self.assertTrue(self.bridge.connections[0].closed)

    def test_wall_offset_uses_the_fields_following_its_week_programme(self):
        cube = MaxCube("fake")
        wall = cube.device_by_rf(WALL.hex().upper())
        self.assertEqual(wall.settings["temperature_offset"], -1)
        self.assertEqual(wall.programme["monday"], [{"temp": 21.5, "until": "24:00"}])
        self.assertTrue(cube.set_temperature_offset(wall, 1.5))
        self.assertEqual(self.bridge.sent[0].hex(), "000011000000112233012a243c0a0a1600")

    def test_old_wall_firmware_can_report_a_programme_without_an_offset(self):
        self.bridge.initial_messages[3] = make_wall_configuration(offset=None)
        cube = MaxCube("fake")
        wall = cube.device_by_rf(WALL.hex().upper())
        self.assertEqual(wall.programme["monday"], [{"temp": 21.5, "until": "24:00"}])
        self.assertIsNone(wall.settings.get("temperature_offset"))
        with self.assertRaisesRegex(ValueError, "did not return"):
            cube.set_temperature_offset(wall, 1)
        self.assertFalse(self.bridge.sent)

    def test_short_lived_mode_uses_one_connection_for_offset_read_and_write(self):
        cube = MaxCube("fake", persistent=False)
        radiator = cube.device_by_rf(HEAD.hex().upper())
        self.assertTrue(cube.set_temperature_offset(radiator, 1))
        self.assertEqual(len(self.bridge.connections), 2)
        self.assertTrue(all(peer.closed for peer in self.bridge.connections))
        self.assertFalse(cube.use_persistent_connection)

    def test_offset_write_requires_fresh_configuration_from_the_same_cube(self):
        cube = MaxCube("fake")
        radiator = cube.device_by_rf(HEAD.hex().upper())
        self.bridge.initial_messages.pop(2)
        with self.assertRaisesRegex(ValueError, "did not return"):
            cube.set_temperature_offset(radiator, 1)
        self.assertTrue(radiator.temperature_config)
        self.assertFalse(radiator.temperature_config_reported)

        self.bridge.initial_messages[0] = Message(
            "H", "CUBE000002,AAAAAA,0113,00000000,00000000,00,32"
        )
        with self.assertRaisesRegex(ValueError, "different MAX! Cube"):
            cube.set_temperature_offset(radiator, 1)
        with self.assertRaisesRegex(ValueError, "different MAX! Cube"):
            cube.update()
        self.assertEqual(cube.serial, "CUBE000001")
        self.assertFalse(self.bridge.sent)

    def test_unchanged_or_invalid_offset_sends_no_telegram(self):
        cube = MaxCube("fake")
        radiator = cube.device_by_rf(HEAD.hex().upper())
        self.assertTrue(cube.set_temperature_offset(radiator, 0))
        for invalid in (-4, -0.25, 4):
            with self.subTest(offset=invalid), self.assertRaises(ValueError):
                cube.set_temperature_offset(radiator, invalid)
        self.assertFalse(self.bridge.sent)

    def test_date_round_trips_with_documented_example(self):
        end = datetime(2011, 8, 29, 2)
        self.assertEqual(decode_holiday_until(bytes.fromhex("9D0B04")), end)
        self.assertEqual(encode_holiday_until(end, datetime(2011, 8, 28)), bytes.fromhex("9D0B04"))
        with self.assertRaises(ValueError):
            encode_holiday_until(datetime(2026, 12, 6, 12, 15), NOW)


if __name__ == "__main__":
    unittest.main()
