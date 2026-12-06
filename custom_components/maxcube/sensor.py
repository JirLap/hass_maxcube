"""Numeric measurements and diagnostics for MAX! Cube."""

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity, SensorStateClass
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MaxCubeConfigEntry
from .entity import MaxCubeEntity, cube_device_info


async def async_setup_entry(
    hass: HomeAssistant, entry: MaxCubeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    entities = [MaxCubeDutyCycle(coordinator), MaxCubeFreeSlots(coordinator)]
    for device in coordinator.data.devices.values():
        if device.is_thermostat():
            entities.append(MaxCubeValveSensor(coordinator, device))
        elif device.is_wallthermostat():
            entities.append(MaxCubeTemperature(coordinator, device))
    async_add_entities(entities)


class MaxCubeValveSensor(MaxCubeEntity, SensorEntity):
    """Report radiator valve opening."""

    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = f"{device.name} Valve"
        self._attr_unique_id = f"{device.serial}_valve"

    @property
    def native_value(self):
        return self.device.valve_position


class MaxCubeTemperature(MaxCubeEntity, SensorEntity):
    """Report the wall thermostat's temperature."""

    _attr_device_class = SensorDeviceClass.TEMPERATURE
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = f"{device.name} Temperature"
        self._attr_unique_id = f"{device.serial}_temperature"

    @property
    def native_value(self):
        return self.device.actual_temperature


class MaxCubeGatewaySensor(CoordinatorEntity, SensorEntity):
    """Base for radio diagnostics reported by the LAN gateway."""

    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_has_entity_name = True
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(self, coordinator, suffix):
        super().__init__(coordinator)
        self._attr_device_info = DeviceInfo(**cube_device_info(coordinator))
        self._attr_unique_id = f"{coordinator.data.serial}_{suffix}"


class MaxCubeDutyCycle(MaxCubeGatewaySensor):
    """Report how much of the radio transmission allowance is in use."""

    _attr_name = "Radio duty cycle"
    _attr_native_unit_of_measurement = PERCENTAGE

    def __init__(self, coordinator):
        super().__init__(coordinator, "duty_cycle")

    @property
    def native_value(self):
        return self.coordinator.data.duty_cycle


class MaxCubeFreeSlots(MaxCubeGatewaySensor):
    """Report the number of free radio-command slots."""

    _attr_name = "Free radio command slots"

    def __init__(self, coordinator):
        super().__init__(coordinator, "free_slots")

    @property
    def native_value(self):
        return self.coordinator.data.free_slots
