import base64
from datetime import datetime
from math import isfinite
import json
import logging
import struct
from typing import Callable

from .device import (
    MAX_CUBE,
    MAX_DEVICE_MODE_AUTOMATIC,
    MAX_DEVICE_MODE_BOOST,
    MAX_DEVICE_MODE_MANUAL,
    MAX_DEVICE_MODE_VACATION,
    MAX_THERMOSTAT,
    MAX_THERMOSTAT_PLUS,
    MAX_WALL_THERMOSTAT,
    MAX_WINDOW_SHUTTER,
    MODE_NAMES,
    MaxDevice,
)
from .room import MaxRoom
from .thermostat import MaxThermostat
from .wallthermostat import MaxWallThermostat
from .windowshutter import MaxWindowShutter

from .commander import Commander

logger = logging.getLogger(__name__)

CMD_SET_PROG = "10"
CMD_SET_MODE = "40"
UNKNOWN = "00"
RF_FLAG_IS_ROOM = "04"
RF_FLAG_IS_DEVICE = "00"
RF_NULL_ADDRESS = "000000"
DEFAULT_PORT = 62910
BOOST_DURATIONS = (0, 5, 10, 15, 20, 25, 30, 60)
MAX_WRITABLE_PERIODS = 7
MAX_ROOM_PERIODS = 13
SECOND_PROGRAMME_PART = 0x10
ROOM_TEMPERATURE_SETTINGS = {
    "comfort_temperature": 0,
    "eco_temperature": 1,
    "max_temperature": 2,
    "min_temperature": 3,
    "window_open_temperature": 5,
}
MIN_TEMPERATURE_OFFSET = -3.5
MAX_TEMPERATURE_OFFSET = 3.5
TEMPERATURE_OFFSET_STEP = 0.5
DAYS = [
    "saturday",
    "sunday",
    "monday",
    "tuesday",
    "wednesday",
    "thursday",
    "friday",
]


class MaxCube(MaxDevice):
    def __init__(
        self,
        host: str,
        port: int = DEFAULT_PORT,
        now: Callable[[], datetime] = datetime.now,
        *,
        persistent: bool = True,
    ):
        super(MaxCube, self).__init__()
        self.__commander = Commander(host, port)
        self.use_persistent_connection = persistent
        self.name = "Cube"
        self.type = MAX_CUBE
        self.firmware_version = None
        self._firmware_number = 0
        self.duty_cycle = None
        self.free_slots = None
        self._has_metadata = False
        self._identity_reported = False
        self.metadata_reported = False
        self.devices = []
        self.rooms = []
        self._now: Callable[[], datetime] = now
        try:
            self.update()
            if not self.serial or not self._has_metadata:
                raise ValueError("Incomplete MAX! Cube handshake")
        except Exception:
            self.disconnect()
            raise

    @property
    def use_persistent_connection(self) -> bool:
        return self.__commander.use_persistent_connection

    @use_persistent_connection.setter
    def use_persistent_connection(self, value: bool) -> None:
        self.__commander.use_persistent_connection = value

    def disconnect(self):
        self.__commander.disconnect()

    def __str__(self):
        return self.describe("CUBE", f"firmware={self.firmware_version}")

    def log(self):
        logger.info(str(self))
        for room in self.rooms:
            logger.info(f" * ROOM {room.name}")
            for device in self.devices_by_room(room):
                logger.info(" --- " + str(device))

    def update(self):
        self._identity_reported = False
        self.metadata_reported = False
        for device in self.devices:
            device.programme_reported = False
            device.temperature_config_reported = False
        try:
            self.__parse_responses(self.__commander.update())
        except (OSError, ValueError):
            self.disconnect()
            raise

    def get_devices(self):
        return self.devices

    def device_by_rf(self, rf):
        for device in self.devices:
            if device.rf_address == rf:
                return device
        return None

    def devices_by_room(self, room):
        rooms = []

        for device in self.devices:
            if device.room_id == room.id:
                rooms.append(device)

        return rooms

    def get_rooms(self):
        return self.rooms

    def room_by_id(self, id):
        for room in self.rooms:
            if room.id == id:
                return room
        return None

    def __parse_responses(self, messages):
        for msg in messages:
            if msg.cmd == "C":
                try:
                    self.parse_c_message(msg.arg)
                except (ValueError, IndexError):
                    logger.warning("Ignoring invalid MAX! device configuration", exc_info=True)
            elif msg.cmd == "H":
                self.parse_h_message(msg.arg)
            elif msg.cmd == "L":
                self.parse_l_message(msg.arg)
            elif msg.cmd == "M":
                try:
                    self.parse_m_message(msg.arg)
                except (IndexError, struct.error) as err:
                    raise ValueError("Invalid MAX! Cube room metadata") from err
            else:
                logger.debug("Ignoring MAX! message type %s", msg.cmd)

    def parse_c_message(self, message):
        rf_address, encoded = message.split(",", 1)
        device = self.device_by_rf(rf_address.upper())
        if device is None:
            return

        data = base64.b64decode(encoded, validate=True)
        device.firmware_version = format_firmware(data[6:7].hex())
        if device.is_thermostat() or device.is_wallthermostat():
            device.comfort_temperature = data[18] / 2
            device.eco_temperature = data[19] / 2
            device.max_temperature = data[20] / 2
            device.min_temperature = data[21] / 2
            # The wall thermostat stores offset/window values after its week profile.
            programme_start = 22 if device.is_wallthermostat() else 29
            programme_end = programme_start + 182
            if len(data) >= programme_end:
                device.programme = get_programme(data[programme_start:programme_end])
                device.programme_reported = True

            if device.is_wallthermostat():
                config = data[18:22] + data[programme_end : programme_end + 2] + b"\0"
            else:
                config = data[18:25]
            if (
                len(config) == 7
                and data[0] == len(data) - 1
                and self.parse_rf_address(data[1:4]) == device.rf_address
                and data[4] == device.type
                and data[8:18] == device.serial.encode("utf-8")
                and config[4] <= 14
            ):
                device.temperature_config = config
                device.temperature_config_reported = True
                device.settings["temperature_offset"] = config[4] / 2 + MIN_TEMPERATURE_OFFSET

        if device.is_thermostat():
            device.valve_config = data[25:29]
            boost_duration = data[25] >> 5
            decalcification_day = data[26] >> 5
            device.settings.update({
                "window_open_temperature": data[23] / 2,
                "window_open_duration_minutes": data[24] * 5,
                "boost_duration_minutes": BOOST_DURATIONS[boost_duration],
                "boost_valve_position": (data[25] & 31) * 5,
                "decalcification_day": DAYS[decalcification_day] if decalcification_day < 7 else None,
                "decalcification_hour": data[26] & 31,
                "maximum_valve_position": round(data[27] * 100 / 255, 1),
                "valve_offset": round(data[28] * 100 / 255, 1),
            })
        elif device.is_windowshutter():
            device.initialized = data[5]

    def parse_h_message(self, message):
        tokens = message.split(",")
        if len(tokens) < 3 or not tokens[0] or len(tokens[1]) != 6 or len(tokens[2]) != 4:
            raise ValueError("Invalid MAX! Cube identity message")
        if self.serial is not None and tokens[0] != self.serial:
            raise ValueError("A different MAX! Cube answered at the configured address")
        self.serial = tokens[0]
        self.rf_address = tokens[1]
        self.firmware_version = format_firmware(tokens[2])
        self._firmware_number = int(tokens[2], 16)
        if len(tokens) >= 7:
            self.duty_cycle = parse_optional_hex(tokens[5], maximum=100)
            self.free_slots = parse_optional_hex(tokens[6], maximum=0xFF)
        self._identity_reported = True

    def parse_m_message(self, message):
        logger.debug("Parsing m_message: " + message)
        data = bytearray(base64.b64decode(message.split(",")[2]))
        if len(data) < 4:
            raise ValueError("Invalid MAX! Cube device list")
        num_rooms = data[2]
        seen_rooms = set()
        seen_devices = set()

        pos = 3
        for _ in range(0, num_rooms):
            room_id = struct.unpack("bb", data[pos : pos + 2])[0]
            name_length = struct.unpack("bb", data[pos : pos + 2])[1]
            pos += 1 + 1
            name = data[pos : pos + name_length].decode("utf-8")
            pos += name_length
            device_rf_address = self.parse_rf_address(data[pos : pos + 3])
            pos += 3

            seen_rooms.add(room_id)
            room = self.room_by_id(room_id)

            if not room:
                room = MaxRoom()
                room.id = room_id
                room.name = name
                self.rooms.append(room)
            else:
                room.name = name
            room.master_rf_address = (
                device_rf_address if device_rf_address != RF_NULL_ADDRESS else None
            )

        num_devices = data[pos]
        pos += 1

        for device_idx in range(0, num_devices):
            device_type = data[pos]
            device_rf_address = self.parse_rf_address(data[pos + 1 : pos + 1 + 3])
            device_serial = data[pos + 4 : pos + 14].decode("utf-8")
            device_name_length = data[pos + 14]
            device_name = data[pos + 15 : pos + 15 + device_name_length].decode("utf-8")
            room_id = data[pos + 15 + device_name_length]

            device = self.device_by_rf(device_rf_address)

            if not device:
                if device_type == MAX_THERMOSTAT or device_type == MAX_THERMOSTAT_PLUS:
                    device = MaxThermostat()

                if device_type == MAX_WINDOW_SHUTTER:
                    device = MaxWindowShutter()

                if device_type == MAX_WALL_THERMOSTAT:
                    device = MaxWallThermostat()

                if device:
                    self.devices.append(device)

            if device:
                seen_devices.add(device_rf_address)
                device.type = device_type
                device.rf_address = device_rf_address
                device.room_id = room_id
                device.name = device_name
                device.serial = device_serial

            pos += 1 + 3 + 10 + device_name_length + 2

        self.rooms = [room for room in self.rooms if room.id in seen_rooms]
        self.devices = [device for device in self.devices if device.rf_address in seen_devices]
        self._has_metadata = self.metadata_reported = True

    def parse_l_message(self, message):
        data = base64.b64decode(message, validate=True)
        reported = []
        pos = 0
        while pos < len(data):
            size = data[pos] + 1
            if size < 7 or pos + size > len(data):
                raise ValueError("Invalid MAX! device state record length")
            frame = data[pos : pos + size]
            device = self.device_by_rf(self.parse_rf_address(frame[1:4]))
            if device is not None:
                if device.is_thermostat() and size < 12:
                    raise ValueError("Incomplete MAX! radiator thermostat record")
                if device.is_wallthermostat() and size < 13:
                    raise ValueError("Incomplete MAX! wall thermostat record")
                reported.append((device, frame))
            pos += size

        for device in self.devices:
            device.reported = False
            device.status_frame = None

        for device, frame in reported:
            device.reported = True
            flags = frame[6]
            device.battery = self.resolve_device_battery(flags)
            device.panel_locked = bool(flags & 0x20)
            device.link_error = bool(flags & 0x40)
            if device.is_windowshutter():
                device.is_open = bool(flags & 3)
                continue

            device.status_frame = frame
            device.mode = self.resolve_device_mode(flags)
            device.target_temperature = (frame[8] & 0x7F) / 2
            device.holiday_until = None
            if device.mode == MAX_DEVICE_MODE_VACATION:
                device.holiday_until = decode_holiday_until(frame[9:12])

            if device.is_wallthermostat():
                actual = (((frame[8] & 0x80) << 1) + frame[12]) / 10
            else:
                device.valve_position = frame[7] if frame[7] <= 100 else None
                actual = None
                if device.mode in (MAX_DEVICE_MODE_MANUAL, MAX_DEVICE_MODE_AUTOMATIC):
                    actual = (((frame[9] & 1) << 8) | frame[10]) / 10

            if actual:
                device.actual_temperature = actual
                device.temperature_reported_at = self._now()

    def set_target_temperature(self, thermostat, temperature):
        return self.set_temperature_mode(thermostat, temperature, None)

    def set_mode(self, thermostat, mode):
        return self.set_temperature_mode(thermostat, None, mode)

    def temperature_command_targets(self, thermostat):
        """Return the thermostats addressed by a room climate command."""
        room = self.room_by_id(thermostat.room_id)
        devices = self.devices_by_room(room) if room is not None and room.id else [thermostat]
        return [device for device in devices if device.is_thermostat() or device.is_wallthermostat()]

    def set_temperature_mode(self, thermostat, temperature, mode, *, until=None):
        """Set a temperature or mode on thermostats in the selected room."""
        if not (thermostat.is_thermostat() or thermostat.is_wallthermostat()):
            raise ValueError("Select a MAX! thermostat")
        resume_programme = mode == MAX_DEVICE_MODE_AUTOMATIC and temperature is None
        if mode is None:
            mode = thermostat.mode
        if mode not in range(4):
            raise ValueError("The thermostat mode is unavailable")
        devices = self.temperature_command_targets(thermostat)
        standalone_radiator = (
            len(devices) == 1 and devices[0] is thermostat and thermostat.is_thermostat()
        )
        standalone_boost = standalone_radiator and mode == MAX_DEVICE_MODE_BOOST and temperature is None
        if temperature is None:
            temperature = 0 if mode == MAX_DEVICE_MODE_AUTOMATIC else thermostat.target_temperature
        if (
            temperature is None
            or not isfinite(temperature)
            or not (4.5 <= temperature <= 30.5 or temperature == 0 and mode == 0)
            or temperature * 2 % 1
        ):
            raise ValueError("Temperature must be 4.5–30.5 °C in 0.5 °C steps")

        target = to_hex(int(temperature * 2) | (mode << 6))
        if mode == MAX_DEVICE_MODE_VACATION:
            end = until or thermostat.holiday_until
            if end is None:
                raise ValueError("The holiday mode needs an end date and time")
            target += encode_holiday_until(end, self._now()).hex()

        header = UNKNOWN + RF_FLAG_IS_DEVICE + CMD_SET_MODE + RF_NULL_ADDRESS
        direct_auto = standalone_radiator and resume_programme
        fallback = None
        if standalone_boost:
            # Mode-only Boost uses setpoint zero and no group ID.
            fallback = header + thermostat.rf_address + "00" + to_hex(MAX_DEVICE_MODE_BOOST << 6)
        elif direct_auto and thermostat.room_id:
            room = self.room_by_id(thermostat.room_id)
            if room is not None:
                # MAX! Local resumes the programme with a room command, also for
                # a room whose only thermostat is a radiator head.
                group_header = UNKNOWN + RF_FLAG_IS_ROOM + CMD_SET_MODE + RF_NULL_ADDRESS
                fallback = group_header + thermostat.rf_address + to_hex(room.id) + target

        for device in devices:
            # MAX! Local omits the group ID when targeting an individual device.
            group_id = "00" if direct_auto else to_hex(device.room_id)
            command = header + device.rf_address + group_id + target
            logger.debug(
                "MAX! climate command for %s (device firmware %s, Cube firmware %s, room %s): "
                "mode=%s, setpoint=%s, resume_programme=%s",
                device.name, device.firmware_version, self.firmware_version, device.room_id,
                MODE_NAMES[mode], temperature, resume_programme,
            )
            try:
                accepted = self._send_radio(command, log_exchange=True)
                if (
                    not accepted and fallback is not None and fallback != command
                    and self.duty_cycle is not None and self.duty_cycle < 100
                    and self.free_slots
                ):
                    logger.debug("MAX! climate trying alternate addressing for %s after rejection", device.name)
                    accepted = self._send_radio(fallback, log_exchange=True)
            except (OSError, ValueError) as err:
                raise OSError(f"{device.name}: delivery could not be confirmed") from err
            if not accepted:
                logger.warning(
                    "MAX! Cube rejected the temperature command for %s (duty cycle %s%%, %s free slots)",
                    device.name, self.duty_cycle, self.free_slots,
                )
                return False
        return True

    def _send_radio(self, command, *, log_exchange=False):
        try:
            return self.__commander.send_radio_msg(command, log_exchange=log_exchange)
        finally:
            if self.__commander.duty_cycle is not None:
                self.duty_cycle = self.__commander.duty_cycle
                self.free_slots = self.__commander.free_slots

    def set_programme(self, thermostat, day, metadata, *, force=False):
        """Write one day's programme in the seven-period format tested on a Cube."""
        if not (thermostat.is_thermostat() or thermostat.is_wallthermostat()):
            raise ValueError("Select a MAX! thermostat")
        if day not in DAYS:
            raise ValueError(f"Unknown weekday: {day}")
        points = normalize_programme(metadata)
        if not force and thermostat.programme.get(day) == points:
            return True

        encoded = [temp_and_time(point["temp"], point["until"]) for point in points]
        encoded.extend([encoded[-1]] * (MAX_WRITABLE_PERIODS - len(encoded)))
        header = UNKNOWN + RF_FLAG_IS_DEVICE + CMD_SET_PROG + RF_NULL_ADDRESS
        address = header + thermostat.rf_address + to_hex(thermostat.room_id)
        weekday = n_from_day_of_week(day)
        return self._send_radio(address + to_hex(weekday) + "".join(encoded))

    def wake_room_for_configuration(self, room_id: int) -> None:
        """Use the room wake-up that the original software sends before configuration."""
        # The old protocol did not acknowledge z: through firmware version 22.
        self.__commander.wake_room(room_id, acknowledge=self._firmware_number > 22)

    def set_room_programme(self, room, thermostat, day, periods) -> bool:
        """Send a room's daily programme using the original group command."""
        if (
            not room.id
            or thermostat.room_id != room.id
            or not (thermostat.is_thermostat() or thermostat.is_wallthermostat())
        ):
            raise ValueError("Select a thermostat in the MAX! Cube room")
        if day not in DAYS:
            raise ValueError(f"Unknown weekday: {day}")
        points = normalize_programme(periods, maximum=MAX_ROOM_PERIODS, native_limits=True)
        encoded = [temp_and_time(point["temp"], point["until"]) for point in points]
        header = UNKNOWN + RF_FLAG_IS_ROOM + CMD_SET_PROG + RF_NULL_ADDRESS
        prefix = header + thermostat.rf_address + to_hex(room.id)
        weekday = n_from_day_of_week(day)
        for offset, size, selector in (
            (0, MAX_WRITABLE_PERIODS, weekday),
            (MAX_WRITABLE_PERIODS, MAX_ROOM_PERIODS - MAX_WRITABLE_PERIODS,
             weekday | SECOND_PROGRAMME_PART),
        ):
            words = encoded[offset : offset + size]
            if not words:
                break
            words.extend([words[-1]] * (size - len(words)))
            if not self._send_radio(prefix + to_hex(selector) + "".join(words)):
                return False
        return True

    def set_room_temperature_setting(self, room, key: str, temperature: float) -> bool:
        """Change one room value while keeping the other settings of each thermostat."""
        if not isfinite(temperature) or not 4.5 <= temperature <= 30.5 or temperature * 2 % 1:
            raise ValueError("Temperature must be 4.5–30.5 °C in 0.5 °C steps")
        index = ROOM_TEMPERATURE_SETTINGS[key]
        devices = room.thermostats(self.devices)
        if not devices or any(not device.temperature_config_reported for device in devices):
            raise ValueError("The Cube did not return temperature settings for every thermostat")

        updates = []
        encoded = int(temperature * 2)
        for device in devices:
            config = device.temperature_config
            if config[index] == encoded:
                continue
            payload = config[:index] + bytes((encoded,)) + config[index + 1 :]
            if payload[2] < payload[3]:
                raise ValueError("The maximum temperature cannot be below the minimum")
            updates.append((device, payload))
        if updates:
            self.wake_room_for_configuration(room.id)
        for device, payload in updates:
            try:
                if not self._send_temperature_configuration(device, payload):
                    return False
            except (OSError, ValueError):
                logger.warning("MAX! Cube did not acknowledge room configuration for %s", device.name)
                return False
        return True

    def _send_temperature_configuration(self, device, payload):
        prefix = "000011000000" + device.rf_address + to_hex(device.room_id)
        return self._send_radio(prefix + payload.hex())

    def set_temperature_offset(self, thermostat, offset: float) -> bool:
        """Change only the offset byte in a freshly read thermostat configuration."""
        if not (thermostat.is_thermostat() or thermostat.is_wallthermostat()):
            raise ValueError("Select a MAX! thermostat")
        if (
            not isfinite(offset)
            or not MIN_TEMPERATURE_OFFSET <= offset <= MAX_TEMPERATURE_OFFSET
            or offset % TEMPERATURE_OFFSET_STEP
        ):
            raise ValueError("Temperature offset must be between -3.5 and 3.5 °C in 0.5 °C steps")

        address, serial, kind = thermostat.rf_address, thermostat.serial, thermostat.type
        self.disconnect()
        persistent = self.use_persistent_connection
        # Keep the read and write on the same connection even in short-lived mode.
        self.use_persistent_connection = True
        try:
            self.update()
            device = self.device_by_rf(address)
            if (
                not self._identity_reported
                or device is None
                or device.serial != serial
                or device.type != kind
                or not device.temperature_config_reported
            ):
                raise ValueError("The Cube did not return this thermostat's temperature configuration")

            config = device.temperature_config
            encoded = int((offset - MIN_TEMPERATURE_OFFSET) / TEMPERATURE_OFFSET_STEP)
            if config[4] == encoded:
                return True

            payload = config[:4] + bytes((encoded,)) + config[5:]
            return self._send_temperature_configuration(device, payload)
        finally:
            self.use_persistent_connection = persistent
            if not persistent:
                self.disconnect()

    def set_boost_configuration(self, thermostat, duration, valve_position=None):
        """Change Boost parameters while preserving the other valve settings."""
        if not thermostat.is_thermostat() or not thermostat.valve_config:
            raise ValueError("Boost configuration needs a radiator thermostat with valve data")
        if duration not in BOOST_DURATIONS:
            raise ValueError("Unsupported MAX! Boost duration")
        previous = thermostat.valve_config
        opening = previous[0] & 31
        if valve_position is not None:
            if valve_position not in range(0, 101, 5):
                raise ValueError("Boost valve opening must be 0–100% in 5% steps")
            opening = int(valve_position) // 5
        config = bytes(((BOOST_DURATIONS.index(duration) << 5) | opening,)) + previous[1:]
        command = "000012000000" + thermostat.rf_address + to_hex(thermostat.room_id)
        return config == previous or self._send_radio(command + config.hex())

    def devices_as_json(self):
        devices = []
        for device in self.devices:
            devices.append(device.to_dict())
        return json.dumps(devices, indent=2)

    def set_programmes_from_config(self, config_file):
        config = json.load(config_file)
        for device_config in config:
            device = self.device_by_rf(device_config["rf_address"])
            programme = device_config["programme"]
            if not programme:
                # e.g. a wall thermostat
                continue
            for day, metadata in programme.items():
                self.set_programme(device, day, metadata)

    @classmethod
    def resolve_device_mode(cls, bits):
        return bits & 3

    @classmethod
    def resolve_device_battery(cls, bits):
        return bits >> 7

    @classmethod
    def parse_rf_address(cls, address):
        return "".join("{:02X}".format(x) for x in address)


def parse_optional_hex(field, *, maximum):
    """Treat unavailable or implausible telemetry as unknown."""
    try:
        value = int(field, 16)
    except ValueError:
        return None
    return value if 0 <= value <= maximum else None


def format_firmware(raw):
    return ".".join(str(int(component, 16)) for component in raw.lstrip("0") or "0")


def decode_holiday_until(data):
    day = data[0] & 0x1F
    month = ((data[0] >> 5) << 1) | (data[1] >> 7)
    year = 2000 + (data[1] & 0x1F)
    half_hours = data[2]
    try:
        return datetime(year, month, day, half_hours // 2, (half_hours % 2) * 30)
    except ValueError:
        return None


def encode_holiday_until(end, current):
    if end.tzinfo is not None:
        end = end.astimezone(current.tzinfo).replace(tzinfo=None)
    if end <= current.replace(tzinfo=None) or not 2000 <= end.year <= 2031:
        raise ValueError("The holiday end must be in the future and in 2000–2031")
    if end.minute not in (0, 30) or end.second or end.microsecond:
        raise ValueError("The holiday end must be on the hour or half-hour")
    return bytes((
        ((end.month >> 1) << 5) | end.day,
        ((end.month & 1) << 7) | (end.year - 2000),
        end.hour * 2 + end.minute // 30,
    ))


def get_programme(data):
    if len(data) != 182:
        raise ValueError("Incomplete MAX! weekly programme")
    programme = {}
    for day, offset in zip(DAYS, range(0, 182, 26)):
        points = []
        for start in range(offset, offset + 26, 2):
            word = int.from_bytes(data[start : start + 2])
            temperature = (word >> 9) / 2
            minutes = (word & 0x1FF) * 5
            hour, minute = divmod(minutes, 60)
            points.append({"temp": temperature, "until": f"{hour:02}:{minute:02}"})
            if minutes == 1440:
                break
        programme[day] = points
    return programme


def n_from_day_of_week(day):
    return DAYS.index(day)


def day_of_week_from_n(day):
    return DAYS[day]


def _parse_until(time):
    try:
        hour, minute = map(int, time.split(":"))
    except (AttributeError, ValueError) as err:
        raise ValueError("Use HH:MM for the end of each period") from err
    if not 0 <= hour <= 24 or not 0 <= minute <= 55 or minute % 5 or hour == 24 and minute:
        raise ValueError("Times must be between 00:00 and 24:00 in 5-minute steps")
    return hour * 60 + minute


def normalize_programme(points, *, maximum=MAX_WRITABLE_PERIODS, native_limits=False):
    if not isinstance(points, list) or not 1 <= len(points) <= maximum:
        raise ValueError(f"Supply from 1 to {maximum} periods for the day")
    normalized = []
    previous_end = 0
    low, high = (4.5, 30.5) if native_limits else (5, 30)
    for point in points:
        try:
            temperature = float(point["temp"])
            until = _parse_until(point["until"])
        except (KeyError, TypeError) as err:
            raise ValueError("Each period needs a temperature and an end time") from err
        if until <= previous_end:
            raise ValueError("Period end times must be strictly increasing")
        if not isfinite(temperature) or not low <= temperature <= high or temperature * 2 % 1:
            raise ValueError(f"Programme temperatures must be {low}–{high} °C in 0.5 °C steps")
        hour, minute = divmod(until, 60)
        normalized.append({"temp": temperature, "until": f"{hour:02}:{minute:02}"})
        previous_end = until
    if previous_end != 1440:
        raise ValueError("The last period must end at 24:00")
    return normalized


def temp_and_time(temp, time):
    return f"{(int(temp * 2) << 9) | (_parse_until(time) // 5):04X}"


def to_hex(value):
    return format(value, "02X")
