"""Coordinate MAX! Cube communication and publish snapshots to entities."""

from asyncio import Lock as AsyncLock, sleep
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
from threading import Lock

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.event import async_call_later
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import now

from .const import DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DOMAIN, OFF_TEMPERATURE
from .maxcube_api.cube import (
    DAYS,
    MAX_ROOM_PERIODS,
    ROOM_TEMPERATURE_SETTINGS,
    MaxCube,
    normalize_programme,
)
from .maxcube_api.device import (
    MAX_DEVICE_MODE_AUTOMATIC,
    MAX_DEVICE_MODE_BOOST,
    MAX_DEVICE_MODE_MANUAL,
    MODE_NAMES,
    MaxDevice,
)
from .maxcube_api.room import MaxRoom

_LOGGER = logging.getLogger(__name__)
SCHEDULE_READBACK_DELAY = 5 * 60
MODE_READBACK_INTERVAL = 3
MODE_READBACK_WINDOW = 12
VALVE_READBACK_INTERVAL = 15
VALVE_READBACK_WINDOW = 120


@dataclass
class CubeSnapshot:
    """Values copied from a completed read."""

    serial: str
    firmware_version: str
    duty_cycle: int | None
    free_slots: int | None
    devices: dict[str, MaxDevice]
    rooms: list[MaxRoom]


@dataclass
class ScheduleWrite:
    """Track one accepted schedule until a new configuration read verifies it."""

    periods: list[dict]
    check_at: float | None
    status: str = "pending"


class MaxCubeCoordinator(DataUpdateCoordinator[CubeSnapshot]):
    """Serialize blocking gateway operations in the executor."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.host = entry.data[CONF_HOST]
        self.port = entry.data.get(CONF_PORT, DEFAULT_PORT)
        self.gateway_device_id: str | None = None
        interval = entry.options.get(
            CONF_SCAN_INTERVAL, entry.data.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        )
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN} {self.host}:{self.port}",
            update_interval=timedelta(seconds=interval),
        )
        self._persistent = interval <= 300
        self._cube: MaxCube | None = None
        self._operation_lock = AsyncLock()
        self._schedule_lock = AsyncLock()
        self._schedule_writes: dict[tuple[str, str], ScheduleWrite] = {}
        self._mode_verifications: dict[int | str, object] = {}
        self._valve_readback_until = 0.0
        self._cancel_valve_readback: Callable[[], None] | None = None
        self._offset_readback_at: float | None = None
        self._room_temperature_readbacks: dict[int, float] = {}
        self._cancel_schedule_readback: Callable[[], None] | None = None
        # A cancelled coroutine may leave an executor job running.
        self._lock = Lock()
        self._closed = False
        self._closing = False

    async def _async_run(self, job, *args):
        async with self._operation_lock:
            return await self.hass.async_add_executor_job(job, *args)

    async def _async_update_data(self) -> CubeSnapshot:
        try:
            return await self._async_run(self._read)
        except (OSError, ValueError) as err:
            raise UpdateFailed(f"Could not read MAX! Cube: {err}") from err

    def _read(self, refresh_configuration: bool = False) -> CubeSnapshot:
        with self._lock:
            if self._closed:
                raise OSError("Connection is closed")
            if self._cube is None:
                self._cube = MaxCube(
                    self.host, self.port, now=now, persistent=self._persistent
                )
            else:
                if refresh_configuration:
                    self._cube.disconnect()
                self._cube.update()

            return self._snapshot()

    def _snapshot(self) -> CubeSnapshot:
        return CubeSnapshot(
            self._cube.serial,
            self._cube.firmware_version,
            self._cube.duty_cycle,
            self._cube.free_slots,
            {device.serial: deepcopy(device) for device in self._cube.devices},
            deepcopy(self._cube.rooms),
        )

    async def async_read_room_programmes(self) -> CubeSnapshot:
        """Return a fresh Cube configuration, including each device's programme."""
        try:
            snapshot = await self._async_run(self._read, True)
        except (OSError, ValueError) as err:
            raise HomeAssistantError(f"Could not read MAX! Cube configuration: {err}") from err
        self.async_set_updated_data(snapshot)
        return snapshot

    async def async_set_room_programme(
        self, room_id: int, changes: dict, expected: dict, members: list[str]
    ) -> dict[str, str]:
        """Write changed days once and queue verification for each room thermostat."""
        if not changes or changes.keys() - set(DAYS) or changes.keys() != expected.keys():
            raise HomeAssistantError("Supply the edited days and the original values for each day")
        try:
            changes = {
                day: normalize_programme(points, maximum=MAX_ROOM_PERIODS, native_limits=True)
                for day, points in changes.items()
            }
        except (TypeError, ValueError, OverflowError) as err:
            raise HomeAssistantError(str(err)) from err

        async with self._schedule_lock:
            if self._closing:
                raise HomeAssistantError("MAX! Cube is closing")
            try:
                snapshot, serials, results = await self._async_run(
                    self._write_room_programme, room_id, changes, expected, members
                )
            except (OSError, ValueError) as err:
                raise HomeAssistantError(f"Could not prepare MAX! Cube room: {err}") from err
            self.async_set_updated_data(snapshot)
            deadline = self.hass.loop.time() + SCHEDULE_READBACK_DELAY
            for day, status in results.items():
                if status == "not_sent":
                    continue
                for serial in serials:
                    self._schedule_writes[serial, day] = ScheduleWrite(
                        changes[day], None if status == "confirmed" else deadline, status
                    )
            self._schedule_readback()
            return results

    def _write_room_programme(self, room_id, changes, expected, members):
        with self._lock:
            cube = self._cube
            if self._closed or cube is None:
                raise OSError("Connection is closed")
            persistent = cube.use_persistent_connection
            cube.disconnect()
            cube.use_persistent_connection = True
            try:
                cube.update()
                if not cube.metadata_reported:
                    raise ValueError("The Cube did not return its room configuration")
                room = cube.room_by_id(room_id)
                devices = room.thermostats(cube.devices) if room is not None and room.id else []
                source = next((device for device in devices if device.programme_reported), None)
                if source is None:
                    raise ValueError("There is no readable thermostat programme in this room")
                serials = [device.serial for device in devices]
                if serials != members:
                    raise ValueError("The room membership changed. Read the room again before saving")
                for day in changes:
                    if any(
                        (write := self._schedule_writes.get((serial, day))) is not None
                        and write.check_at is not None
                        for serial in serials
                    ):
                        raise ValueError(f"A {day} programme write is still being verified")
                    if source.programme.get(day) != expected[day]:
                        raise ValueError(f"The {day} programme changed. Read the room again before saving")
                results = dict.fromkeys(changes, "not_sent")
                needs_write = []
                for day in DAYS:
                    if day not in changes:
                        continue
                    if all(
                        device.programme_reported and device.programme.get(day) == changes[day]
                        for device in devices
                    ):
                        results[day] = "confirmed"
                    else:
                        needs_write.append(day)
                if needs_write:
                    cube.wake_room_for_configuration(room.id)
                for day in needs_write:
                    try:
                        accepted = cube.set_room_programme(room, devices[0], day, changes[day])
                    except (OSError, ValueError):
                        _LOGGER.warning("MAX! Cube did not acknowledge room %s on %s", room.id, day)
                        results[day] = "delivery_unknown"
                        break
                    if not accepted:
                        results[day] = "rejected"
                        break
                    results[day] = "pending"
                return self._snapshot(), serials, results
            finally:
                cube.use_persistent_connection = persistent
                if not persistent:
                    cube.disconnect()

    async def async_set_room_temperature(self, room_id: int, key: str, value: float) -> None:
        """Set a room configuration value and refresh the member thermostats."""
        async with self._schedule_lock:
            if self._closing:
                raise HomeAssistantError("MAX! Cube is closing")
            if room_id in self._room_temperature_readbacks or self._offset_readback_at is not None:
                raise HomeAssistantError("A temperature setting is still being verified")
            room = next((room for room in self.data.rooms if room.id == room_id), None)
            if room is None:
                raise HomeAssistantError("The MAX! Cube room is unavailable")
            members = [device.serial for device in room.thermostats(self.data.devices.values())]
            try:
                accepted = await self._async_run(
                    self._write_room_temperature, room_id, members, key, value
                )
            except (OSError, ValueError) as err:
                raise HomeAssistantError(f"Could not complete the room temperature command: {err}") from err
            finally:
                await self.async_refresh()

            index = ROOM_TEMPERATURE_SETTINGS[key]
            if not self.last_update_success or any(
                (device := self.data.devices.get(serial)) is None
                or not device.temperature_config_reported
                or device.temperature_config[index] != round(value * 2)
                for serial in members
            ):
                self._room_temperature_readbacks[room_id] = (
                    self.hass.loop.time() + SCHEDULE_READBACK_DELAY
                )
                self._schedule_readback()
            if not accepted:
                raise HomeAssistantError("The Cube rejected a thermostat write. Check the room values.")

    def _write_room_temperature(self, room_id, members, key, value):
        with self._lock:
            cube = self._cube
            if self._closed or cube is None:
                raise OSError("Connection is closed")
            persistent = cube.use_persistent_connection
            cube.disconnect()
            cube.use_persistent_connection = True
            try:
                cube.update()
                room = cube.room_by_id(room_id)
                if not cube.metadata_reported or room is None or not room.id:
                    raise ValueError("The Cube did not return this room")
                if [device.serial for device in room.thermostats(cube.devices)] != members:
                    raise ValueError("The room membership changed")
                return cube.set_room_temperature_setting(room, key, value)
            finally:
                cube.disconnect()
                cube.use_persistent_connection = persistent

    async def async_write(
        self,
        serial: str,
        action: Callable[[MaxCube, MaxDevice], bool],
        *,
        refresh_configuration: bool = False,
        immediate_refresh: bool = False,
    ) -> None:
        """Run an action on the current device and request a readback."""
        try:
            accepted = await self._async_run(
                self._write, serial, action, refresh_configuration
            )
        except (OSError, ValueError) as err:
            raise HomeAssistantError(f"MAX! Cube could not complete the command: {err}") from err
        finally:
            if refresh_configuration or immediate_refresh:
                await self.async_refresh()
            else:
                await self.async_request_refresh()

        if not accepted:
            raise HomeAssistantError(
                "MAX! Cube rejected at least one command. Check the refreshed device state."
            )

    async def async_set_temperature_mode(
        self,
        serial: str,
        temperature: float | None,
        mode: int | None,
        *,
        until: datetime | None = None,
    ) -> None:
        """Send a room climate command and check the reported mode and valve positions."""
        device = self.data.devices.get(serial)
        room_id = device.room_id if device is not None else None
        key = (
            room_id
            if room_id and any(room.id == room_id for room in self.data.rooms)
            else serial
        )
        self._mode_verifications.pop(key, None)
        switching_off = mode == MAX_DEVICE_MODE_MANUAL and temperature == OFF_TEMPERATURE
        confirm_mode = mode == MAX_DEVICE_MODE_BOOST or switching_off or (
            mode == MAX_DEVICE_MODE_AUTOMATIC and temperature is None
        )
        verification = object()
        targets: dict[str, str] = {}

        def write(cube: MaxCube, device: MaxDevice) -> bool:
            if confirm_mode:
                targets.update(
                    (target.serial, target.name or target.serial)
                    for target in cube.temperature_command_targets(device)
                )
            return cube.set_temperature_mode(device, temperature, mode, until=until)

        if confirm_mode:
            self._mode_verifications[key] = verification
        try:
            await self.async_write(serial, write, immediate_refresh=confirm_mode)
            if confirm_mode and mode is not None:
                self._valve_readback_until = self.hass.loop.time() + VALVE_READBACK_WINDOW
                self._schedule_valve_readback()
                await self._async_verify_mode(
                    key, verification, targets, mode, OFF_TEMPERATURE if switching_off else None
                )
        finally:
            if self._mode_verifications.get(key) is verification:
                del self._mode_verifications[key]

    async def _async_verify_mode(
        self,
        key: int | str,
        verification: object,
        targets: dict[str, str],
        mode: int,
        expected_temperature: float | None = None,
    ) -> None:
        """Read thermostat modes without sending any further radio commands."""
        deadline = self.hass.loop.time() + MODE_READBACK_WINDOW
        missing = targets.copy()
        while not self._closing and self._mode_verifications.get(key) is verification:
            if _LOGGER.isEnabledFor(logging.DEBUG):
                self._log_mode_readback(key, missing, mode)
            if self.last_update_success:
                missing = {
                    serial: name
                    for serial, name in missing.items()
                    if (device := self.data.devices.get(serial)) is None
                    or not device.reported
                    or device.mode != mode
                    or (
                        expected_temperature is not None
                        and device.target_temperature != expected_temperature
                    )
                }
            if not missing:
                _LOGGER.debug("MAX! climate readback confirmed %s for %s", MODE_NAMES[mode], key)
                return

            remaining = deadline - self.hass.loop.time()
            if remaining <= 0:
                devices = ", ".join(missing.values())
                _LOGGER.debug("MAX! climate readback timed out waiting for %s on %s", MODE_NAMES[mode], devices)
                if mode == MAX_DEVICE_MODE_BOOST:
                    raise HomeAssistantError(
                        f"MAX! Cube accepted Boost, but these devices have not reported it yet: {devices}.",
                        translation_domain=DOMAIN,
                        translation_key="boost_unconfirmed",
                        translation_placeholders={"devices": devices},
                    )
                raise HomeAssistantError(
                    f"MAX! Cube accepted the mode change, but these devices have not reported it yet: {devices}.",
                    translation_domain=DOMAIN,
                    translation_key="climate_mode_unconfirmed",
                    translation_placeholders={"devices": devices},
                )

            await sleep(min(remaining, MODE_READBACK_INTERVAL))
            if not self._closing and self._mode_verifications.get(key) is verification:
                await self.async_refresh()

    def _log_mode_readback(self, key: int | str, targets: dict[str, str], mode: int) -> None:
        if not self.last_update_success:
            _LOGGER.debug("MAX! climate readback failed for %s because the Cube poll failed", key)
            return
        for serial, name in targets.items():
            device = self.data.devices.get(serial)
            if device is None or not device.reported:
                _LOGGER.debug("MAX! climate readback for %s: no L: record", name)
                continue
            _LOGGER.debug(
                "MAX! climate readback for %s: expected=%s, reported=%s, setpoint=%s, "
                "valve=%s, link_error=%s, panel_locked=%s, L record=%s",
                name, MODE_NAMES[mode], MODE_NAMES.get(device.mode), device.target_temperature,
                getattr(device, "valve_position", None), device.link_error, device.panel_locked,
                device.status_frame.hex() if device.status_frame is not None else None,
            )

    @callback
    def _schedule_valve_readback(self) -> None:
        if self._closing or self._cancel_valve_readback is not None:
            return
        remaining = self._valve_readback_until - self.hass.loop.time()
        if remaining > 0:
            self._cancel_valve_readback = async_call_later(
                self.hass, min(remaining, VALVE_READBACK_INTERVAL), self._async_read_valves
            )

    async def _async_read_valves(self, _now: datetime) -> None:
        """Refresh reported positions after the devices have changed mode."""
        try:
            if not self._closing:
                await self.async_refresh()
        finally:
            self._cancel_valve_readback = None
            self._schedule_valve_readback()

    def _write(
        self,
        serial: str,
        action: Callable[[MaxCube, MaxDevice], bool],
        refresh_configuration: bool,
    ) -> bool:
        with self._lock:
            if self._closed or self._cube is None:
                raise OSError("Connection is closed")
            for device in self._cube.devices:
                if device.serial == serial and device.reported:
                    try:
                        return action(self._cube, device)
                    finally:
                        if refresh_configuration:
                            self._cube.disconnect()
            raise OSError("Device did not report in the latest update")

    async def async_set_temperature_offset(self, serial: str, offset: float) -> None:
        """Set a thermostat offset and read its configuration back."""
        def write(cube: MaxCube, device: MaxDevice) -> bool:
            return cube.set_temperature_offset(device, offset)

        async with self._schedule_lock:
            if self._closing:
                raise HomeAssistantError("MAX! Cube is closing")
            device = self.data.devices.get(serial)
            if device is not None and device.room_id in self._room_temperature_readbacks:
                raise HomeAssistantError("A temperature setting is still being verified")
            await self.async_write(serial, write, refresh_configuration=True)
            device = self.data.devices.get(serial)
            if (
                not self.last_update_success
                or device is None
                or not device.temperature_config_reported
                or device.settings.get("temperature_offset") != offset
            ):
                self._offset_readback_at = self.hass.loop.time() + SCHEDULE_READBACK_DELAY
                self._schedule_readback()

    async def async_set_day_schedule(
        self, serial: str, day: str, periods: list[dict], *, dry_run: bool = False
    ) -> str:
        """Send a daily programme once and return the current verification state."""
        try:
            periods = normalize_programme(periods)
        except ValueError as err:
            raise HomeAssistantError(str(err)) from err
        if dry_run:
            return "validated"
        key = (serial, day)
        async with self._schedule_lock:
            if self._closing:
                raise HomeAssistantError("MAX! Cube is closing")
            previous = self._schedule_writes.get(key)
            pending = previous is not None and previous.check_at is not None
            if pending and previous.periods == periods:
                return "pending"
            if not pending and self.last_update_success and self._programme_matches(
                self.data, serial, day, periods
            ):
                self._schedule_writes[key] = ScheduleWrite(periods, None, "confirmed")
                return "confirmed"

            def write(cube: MaxCube, device: MaxDevice) -> bool:
                return cube.set_programme(device, day, periods, force=True)

            await self.async_write(serial, write)
            self._schedule_writes[key] = ScheduleWrite(
                periods, self.hass.loop.time() + SCHEDULE_READBACK_DELAY
            )
            self._schedule_readback()
            return "pending"

    @callback
    def async_schedule_status(self, serial: str) -> dict[str, str]:
        """Return the most recent write status for each requested day."""
        return {
            day: write.status
            for (device_serial, day), write in self._schedule_writes.items()
            if device_serial == serial
        }

    @staticmethod
    def _programme_matches(snapshot: CubeSnapshot, serial: str, day: str, periods: list[dict]) -> bool:
        device = snapshot.devices.get(serial)
        return (
            device is not None
            and device.programme_reported
            and device.programme.get(day) == periods
        )

    @callback
    def _schedule_readback(self) -> None:
        if self._closing or self._cancel_schedule_readback is not None:
            return
        deadlines = [
            write.check_at for write in self._schedule_writes.values() if write.check_at is not None
        ]
        if self._offset_readback_at is not None:
            deadlines.append(self._offset_readback_at)
        deadlines.extend(self._room_temperature_readbacks.values())
        deadline = min(deadlines, default=None)
        if deadline is not None:
            self._cancel_schedule_readback = async_call_later(
                self.hass, max(0, deadline - self.hass.loop.time()), self._async_check_configuration
            )

    async def _async_check_configuration(self, _now: datetime) -> None:
        """Read configuration once for the due writes without sending any radio command."""
        async with self._schedule_lock:
            self._cancel_schedule_readback = None
            if self._closing:
                return
            current = self.hass.loop.time()
            due = {
                key: write
                for key, write in self._schedule_writes.items()
                if write.check_at is not None and write.check_at <= current
            }
            offset_due = self._offset_readback_at is not None and self._offset_readback_at <= current
            if offset_due:
                self._offset_readback_at = None
            temperature_due = [
                room for room, deadline in self._room_temperature_readbacks.items()
                if deadline <= current
            ]
            for room in temperature_due:
                del self._room_temperature_readbacks[room]
            if due or offset_due or temperature_due:
                try:
                    snapshot = await self._async_run(self._read, True)
                except (OSError, ValueError) as err:
                    _LOGGER.warning("Could not read MAX! Cube schedule for verification: %s", err)
                    snapshot = None
                if self._closing:
                    return
                for (serial, day), write in due.items():
                    write.check_at = None
                    if snapshot is not None and self._programme_matches(
                        snapshot, serial, day, write.periods
                    ):
                        write.status = "confirmed"
                    else:
                        write.status = "sent_not_confirmed"
                        _LOGGER.warning("MAX! Cube has not confirmed the %s schedule for %s", day, serial)
                if snapshot is not None:
                    self.async_set_updated_data(snapshot)
            self._schedule_readback()

    async def async_close(self) -> None:
        """Close the socket after any ongoing gateway operation."""
        self._closing = True
        if self._cancel_valve_readback is not None:
            self._cancel_valve_readback()
            self._cancel_valve_readback = None
        if self._cancel_schedule_readback is not None:
            self._cancel_schedule_readback()
            self._cancel_schedule_readback = None
        async with self._schedule_lock:
            await self._async_run(self._close)

    def _close(self) -> None:
        with self._lock:
            self._closed = True
            if self._cube is not None:
                self._cube.disconnect()
                self._cube = None
