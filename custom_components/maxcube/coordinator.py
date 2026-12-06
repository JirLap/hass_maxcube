"""Coordinate MAX! Cube communication and publish snapshots to entities."""

from asyncio import Lock as AsyncLock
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

from .const import DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DOMAIN
from .maxcube_api.cube import MaxCube, normalize_programme
from .maxcube_api.device import MaxDevice

_LOGGER = logging.getLogger(__name__)
SCHEDULE_READBACK_DELAY = 5 * 60


@dataclass
class CubeSnapshot:
    """Values copied from a completed read."""

    serial: str
    firmware_version: str
    duty_cycle: int | None
    free_slots: int | None
    devices: dict[str, MaxDevice]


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
        self._offset_readback_at: float | None = None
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

            return CubeSnapshot(
                self._cube.serial,
                self._cube.firmware_version,
                self._cube.duty_cycle,
                self._cube.free_slots,
                {device.serial: deepcopy(device) for device in self._cube.devices},
            )

    async def async_write(
        self,
        serial: str,
        action: Callable[[MaxCube, MaxDevice], bool],
        *,
        refresh_configuration: bool = False,
    ) -> None:
        """Run an action on the current device and request a readback."""
        try:
            accepted = await self._async_run(
                self._write, serial, action, refresh_configuration
            )
        except (OSError, ValueError) as err:
            raise HomeAssistantError(f"MAX! Cube could not complete the command: {err}") from err
        finally:
            if refresh_configuration:
                await self.async_refresh()
            else:
                await self.async_request_refresh()

        if not accepted:
            raise HomeAssistantError(
                "MAX! Cube rejected at least one command. Check the refreshed device state."
            )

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
            if due or offset_due:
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
