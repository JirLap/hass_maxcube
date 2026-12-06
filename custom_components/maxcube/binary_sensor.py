"""Binary sensors for MAX! devices."""

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MaxCubeConfigEntry
from .entity import MaxCubeEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: MaxCubeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = []
    for device in coordinator.data.devices.values():
        entities.append(MaxCubeBattery(coordinator, device))
        entities.append(MaxCubeLinkProblem(coordinator, device))
        if device.is_windowshutter():
            entities.append(MaxCubeShutter(coordinator, device))
        else:
            entities.append(MaxCubePanelLock(coordinator, device))
    async_add_entities(entities)


class MaxCubeShutter(MaxCubeEntity, BinarySensorEntity):
    """Indicate an open window."""

    _attr_device_class = BinarySensorDeviceClass.WINDOW
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = device.name
        self._attr_unique_id = device.serial

    @property
    def is_on(self):
        return self.device.is_open


class MaxCubeBattery(MaxCubeEntity, BinarySensorEntity):
    """Indicate when a device reports a low battery."""

    _attr_device_class = BinarySensorDeviceClass.BATTERY
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = f"{device.name} Battery Low"
        self._attr_unique_id = f"{device.serial}_battery"

    @property
    def is_on(self):
        return None if self.device.battery is None else bool(self.device.battery)


class MaxCubeLinkProblem(MaxCubeEntity, BinarySensorEntity):
    """Expose the device's radio link error flag."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = f"{device.name} Radio Link Problem"
        self._attr_unique_id = f"{device.serial}_link_error"

    @property
    def is_on(self):
        return self.device.link_error


class MaxCubePanelLock(MaxCubeEntity, BinarySensorEntity):
    """Expose the front-panel lock flag on thermostats."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_entity_registry_enabled_default = False

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = f"{device.name} Panel Locked"
        self._attr_unique_id = f"{device.serial}_panel_locked"

    @property
    def is_on(self):
        return self.device.panel_locked
