"""Editable MAX! thermostat settings."""

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import EntityCategory, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import MaxCubeConfigEntry
from .coordinator import MaxCubeCoordinator
from .entity import MaxCubeEntity
from .maxcube_api.cube import (
    MAX_TEMPERATURE_OFFSET,
    MIN_TEMPERATURE_OFFSET,
    TEMPERATURE_OFFSET_STEP,
)
from .maxcube_api.device import MaxDevice


async def async_setup_entry(
    hass: HomeAssistant, entry: MaxCubeConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        MaxCubeTemperatureOffset(coordinator, device)
        for device in coordinator.data.devices.values()
        if device.is_thermostat() or device.is_wallthermostat()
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
