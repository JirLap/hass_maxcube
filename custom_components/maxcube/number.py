"""Editable MAX! thermostat settings."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import MaxCubeConfigEntry
from .const import DOMAIN
from .coordinator import MaxCubeCoordinator
from .entity import MaxCubeEntity
from .maxcube_api.cube import (
    MAX_TEMPERATURE_OFFSET,
    MIN_TEMPERATURE_OFFSET,
    ROOM_TEMPERATURE_SETTINGS,
    TEMPERATURE_OFFSET_STEP,
)
from .maxcube_api.device import MaxDevice
from .maxcube_api.room import MaxRoom


async def async_setup_entry(
    hass: HomeAssistant, entry: MaxCubeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        MaxCubeTemperatureOffset(coordinator, device)
        for device in coordinator.data.devices.values()
        if device.is_thermostat() or device.is_wallthermostat()
    )
    async_add_entities(
        MaxCubeRoomTemperature(coordinator, room, key, index)
        for room in coordinator.data.rooms
        if room.id and room.thermostats(coordinator.data.devices.values())
        for key, index in ROOM_TEMPERATURE_SETTINGS.items()
    )


class MaxCubeTemperatureOffset(MaxCubeEntity, NumberEntity):
    """Display and set the thermostat's native temperature correction."""

    _attr_has_entity_name = True
    _attr_translation_key = "temperature_offset"
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.TEMPERATURE_DELTA
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = MIN_TEMPERATURE_OFFSET
    _attr_native_max_value = MAX_TEMPERATURE_OFFSET
    _attr_native_step = TEMPERATURE_OFFSET_STEP

    def __init__(self, coordinator: MaxCubeCoordinator, device: MaxDevice) -> None:
        super().__init__(coordinator, device)
        self._attr_unique_id = f"{device.serial}_temperature_offset"

    @property
    def native_value(self) -> float | None:
        return self.device.settings.get("temperature_offset")

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_temperature_offset(self._serial, value)


class MaxCubeRoomTemperature(CoordinatorEntity[MaxCubeCoordinator], NumberEntity):
    """Display a temperature setting for the room and update all its thermostats."""

    _attr_has_entity_name = True
    _attr_entity_category = EntityCategory.CONFIG
    _attr_device_class = NumberDeviceClass.TEMPERATURE
    _attr_mode = NumberMode.BOX
    _attr_native_unit_of_measurement = UnitOfTemperature.CELSIUS
    _attr_native_min_value = 4.5
    _attr_native_max_value = 30.5
    _attr_native_step = 0.5

    def __init__(self, coordinator: MaxCubeCoordinator, room: MaxRoom, key: str, index: int):
        super().__init__(coordinator)
        self._room_id = room.id
        self._index = index
        self._attr_translation_key = key
        identifier = f"{coordinator.data.serial}_room_{room.id}"
        self._attr_unique_id = f"{identifier}_{key}"
        self._attr_device_info = {
            "identifiers": {(DOMAIN, identifier)},
            "name": room.name,
            "manufacturer": "eQ-3 Max",
            "model": "MAX! Room",
            "via_device_id": coordinator.gateway_device_id,
        }

    @property
    def native_value(self) -> float | None:
        room = next((room for room in self.coordinator.data.rooms if room.id == self._room_id), None)
        if room is None:
            return None
        thermostats = room.thermostats(self.coordinator.data.devices.values())
        if not thermostats or any(device.temperature_config is None for device in thermostats):
            return None
        return thermostats[0].temperature_config[self._index] / 2

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_room_temperature(self._room_id, self.translation_key, value)
