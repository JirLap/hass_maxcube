"""Coordinate MAX! Cube communication and publish snapshots to entities."""

from asyncio import Lock as AsyncLock
from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import timedelta
import logging
from threading import Lock

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import CONF_HOST, CONF_PORT, CONF_SCAN_INTERVAL
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util.dt import now

from .const import DEFAULT_PORT, DEFAULT_SCAN_INTERVAL, DOMAIN
from .maxcube_api.cube import MaxCube
from .maxcube_api.device import MaxDevice

_LOGGER = logging.getLogger(__name__)


@dataclass
class CubeSnapshot:
    """Values copied from a completed read."""

    serial: str
    firmware_version: str
    duty_cycle: int | None
    free_slots: int | None
    devices: dict[str, MaxDevice]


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
        # A cancelled coroutine may leave an executor job running.
        self._lock = Lock()
        self._closed = False

    async def _async_run(self, job, *args):
        async with self._operation_lock:
            return await self.hass.async_add_executor_job(job, *args)

    async def _async_update_data(self) -> CubeSnapshot:
        try:
            return await self._async_run(self._read)
        except (OSError, ValueError) as err:
            raise UpdateFailed(f"Could not read MAX! Cube: {err}") from err

    def _read(self) -> CubeSnapshot:
        with self._lock:
            if self._closed:
                raise OSError("Connection is closed")
            if self._cube is None:
                self._cube = MaxCube(
                    self.host, self.port, now=now, persistent=self._persistent
                )
            else:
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

    async def async_close(self) -> None:
        """Close the socket after any ongoing gateway operation."""
        await self._async_run(self._close)

    def _close(self) -> None:
        with self._lock:
            self._closed = True
            if self._cube is not None:
                self._cube.disconnect()
                self._cube = None
