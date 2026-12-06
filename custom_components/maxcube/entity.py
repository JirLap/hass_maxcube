"""Shared MAX! Cube entity behavior."""

from homeassistant.helpers.entity import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import MaxCubeCoordinator
from .maxcube_api.device import MaxDevice


def cube_device_info(coordinator: MaxCubeCoordinator) -> dict:
    """Identify the LAN gateway in the device registry."""
    snapshot = coordinator.data
    return {
        "identifiers": {(DOMAIN, snapshot.serial)},
        "name": f"MAX! Cube {snapshot.serial}",
        "manufacturer": "eQ-3 Max",
        "model": "Cube LAN Gateway",
        "sw_version": snapshot.firmware_version,
    }


class MaxCubeEntity(CoordinatorEntity[MaxCubeCoordinator]):
    """Read from the latest published state of a single device."""

    def __init__(self, coordinator: MaxCubeCoordinator, device: MaxDevice) -> None:
        super().__init__(coordinator)
        self._serial = device.serial
        self._last_device = device
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device.serial)},
            name=device.name,
            manufacturer="eQ-3 Max",
            model=device.model_name,
            via_device_id=coordinator.gateway_device_id,
            sw_version=device.firmware_version,
        )

    @property
    def device(self) -> MaxDevice:
        """Return the snapshot for this entity."""
        return self.coordinator.data.devices.get(self._serial, self._last_device)

    @property
    def available(self) -> bool:
        device = self.coordinator.data.devices.get(self._serial)
        return super().available and device is not None and device.reported
