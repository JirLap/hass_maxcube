"""Support for MAX! thermostats and radiator valves."""

from datetime import datetime
from typing import Any

from homeassistant.components.climate import (
    PRESET_AWAY,
    PRESET_BOOST,
    PRESET_COMFORT,
    PRESET_ECO,
    PRESET_NONE,
    ClimateEntity,
    ClimateEntityFeature,
    HVACAction,
    HVACMode,
)
from homeassistant.const import ATTR_TEMPERATURE, UnitOfTemperature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.util import dt as dt_util

from . import MaxCubeConfigEntry
from .entity import MaxCubeEntity
from .maxcube_api.device import (
    MAX_DEVICE_MODE_AUTOMATIC,
    MAX_DEVICE_MODE_BOOST,
    MAX_DEVICE_MODE_MANUAL,
    MAX_DEVICE_MODE_VACATION,
    MODE_NAMES,
)

OFF_TEMPERATURE = 4.5
ON_TEMPERATURE = 30.5
MIN_TEMPERATURE = 5.0
MAX_TEMPERATURE = 30.0
PRESET_ON = "on"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: MaxCubeConfigEntry,
    async_add_entities: AddEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data
    async_add_entities(
        MaxCubeClimate(coordinator, device)
        for device in coordinator.data.devices.values()
        if device.is_thermostat() or device.is_wallthermostat()
    )


class MaxCubeClimate(MaxCubeEntity, ClimateEntity):
    """Climate controls for a MAX! thermostat."""

    _attr_hvac_modes = [HVACMode.OFF, HVACMode.AUTO, HVACMode.HEAT]
    _attr_supported_features = (
        ClimateEntityFeature.TARGET_TEMPERATURE
        | ClimateEntityFeature.PRESET_MODE
        | ClimateEntityFeature.TURN_ON
        | ClimateEntityFeature.TURN_OFF
    )
    _attr_native_temperature_unit = UnitOfTemperature.CELSIUS
    _attr_target_temperature_step = 0.5
    _attr_preset_modes = [PRESET_NONE, PRESET_BOOST, PRESET_COMFORT, PRESET_ECO, PRESET_ON]

    def __init__(self, coordinator, device):
        super().__init__(coordinator, device)
        self._attr_name = device.name
        self._attr_unique_id = device.serial

    @property
    def min_temp(self):
        return max(self.device.min_temperature or MIN_TEMPERATURE, MIN_TEMPERATURE)

    @property
    def max_temp(self):
        return min(self.device.max_temperature or MAX_TEMPERATURE, MAX_TEMPERATURE)

    @property
    def native_current_temperature(self):
        return self.device.actual_temperature

    @property
    def native_target_temperature(self):
        temperature = self.device.target_temperature
        return temperature if temperature is not None and self.min_temp <= temperature <= self.max_temp else None

    @property
    def hvac_mode(self):
        mode = self.device.mode
        if mode is None:
            return None
        if mode == MAX_DEVICE_MODE_AUTOMATIC:
            return HVACMode.AUTO
        if mode == MAX_DEVICE_MODE_MANUAL and self.device.target_temperature == OFF_TEMPERATURE:
            return HVACMode.OFF
        return HVACMode.HEAT

    @property
    def hvac_action(self):
        if self.device.is_thermostat():
            valves = [self.device.valve_position]
        else:
            valves = [
                device.valve_position
                for device in self.coordinator.data.devices.values()
                if device.reported and device.is_thermostat() and device.room_id == self.device.room_id
            ]
        if any(position for position in valves):
            return HVACAction.HEATING
        if self.hvac_mode == HVACMode.OFF:
            return HVACAction.OFF
        if any(position is not None for position in valves):
            return HVACAction.IDLE
        return None

    @property
    def preset_mode(self):
        device = self.device
        if device.mode == MAX_DEVICE_MODE_MANUAL and device.target_temperature is not None:
            if device.target_temperature == device.comfort_temperature:
                return PRESET_COMFORT
            if device.target_temperature == device.eco_temperature:
                return PRESET_ECO
            if device.target_temperature == ON_TEMPERATURE:
                return PRESET_ON
        if device.mode == MAX_DEVICE_MODE_BOOST:
            return PRESET_BOOST
        if device.mode == MAX_DEVICE_MODE_VACATION:
            return PRESET_AWAY
        return PRESET_NONE

    @property
    def preset_modes(self):
        if self.device.mode == MAX_DEVICE_MODE_VACATION:
            return [*self._attr_preset_modes, PRESET_AWAY]
        return self._attr_preset_modes

    @property
    def extra_state_attributes(self):
        device = self.device
        attributes = {
            "max_mode": MODE_NAMES.get(device.mode),
            "comfort_temperature": device.comfort_temperature,
            "eco_temperature": device.eco_temperature,
            **device.settings,
        }
        if device.is_thermostat():
            attributes["valve_position"] = device.valve_position
        if device.temperature_reported_at is not None:
            attributes["temperature_reported_at"] = device.temperature_reported_at.isoformat()
        if device.holiday_until is not None:
            attributes["holiday_until"] = device.holiday_until.replace(
                tzinfo=dt_util.get_default_time_zone()
            ).isoformat()
        return attributes

    async def _async_set_target(self, mode, temperature=None, *, until=None):
        def write(cube, device):
            return cube.set_temperature_mode(device, temperature, mode, until=until)

        await self.coordinator.async_write(self._serial, write)

    async def async_set_hvac_mode(self, hvac_mode: HVACMode) -> None:
        await self._async_apply_hvac_mode(hvac_mode, None)

    async def _async_apply_hvac_mode(self, hvac_mode, temperature):
        if hvac_mode == HVACMode.OFF:
            await self._async_set_target(MAX_DEVICE_MODE_MANUAL, OFF_TEMPERATURE)
        elif hvac_mode == HVACMode.HEAT:
            if temperature is None:
                temperature = self.native_target_temperature or self.min_temp
            await self._async_set_target(MAX_DEVICE_MODE_MANUAL, temperature)
        elif hvac_mode == HVACMode.AUTO:
            await self._async_set_target(MAX_DEVICE_MODE_AUTOMATIC, temperature)
        else:
            raise HomeAssistantError(f"Unsupported MAX! HVAC mode: {hvac_mode}")

    async def async_set_temperature(self, **kwargs: Any) -> None:
        temperature = kwargs.get(ATTR_TEMPERATURE)
        if (hvac_mode := kwargs.get("hvac_mode")) is not None:
            await self._async_apply_hvac_mode(hvac_mode, temperature)
        elif temperature is not None:
            await self._async_set_target(None, temperature)

    async def async_turn_on(self) -> None:
        await self.async_set_hvac_mode(HVACMode.AUTO)

    async def async_turn_off(self) -> None:
        await self.async_set_hvac_mode(HVACMode.OFF)

    async def async_set_preset_mode(self, preset_mode: str) -> None:
        if preset_mode == PRESET_COMFORT and self.device.comfort_temperature is not None:
            await self._async_set_target(MAX_DEVICE_MODE_MANUAL, self.device.comfort_temperature)
        elif preset_mode == PRESET_ECO and self.device.eco_temperature is not None:
            await self._async_set_target(MAX_DEVICE_MODE_MANUAL, self.device.eco_temperature)
        elif preset_mode == PRESET_ON:
            await self._async_set_target(MAX_DEVICE_MODE_MANUAL, ON_TEMPERATURE)
        elif preset_mode == PRESET_BOOST:
            await self._async_set_target(MAX_DEVICE_MODE_BOOST)
        elif preset_mode == PRESET_NONE:
            await self._async_set_target(MAX_DEVICE_MODE_AUTOMATIC)
        elif preset_mode == PRESET_AWAY:
            raise HomeAssistantError("Use maxcube.set_holiday to set a temperature and an end time")
        else:
            raise HomeAssistantError(f"MAX! preset is unavailable: {preset_mode}")

    async def async_set_holiday(self, temperature: float, until: datetime) -> None:
        """Set a temperature with an expiry managed by the MAX! device."""
        if not self.min_temp <= temperature <= self.max_temp:
            raise HomeAssistantError(f"Temperature must be {self.min_temp}–{self.max_temp} °C")
        await self._async_set_target(MAX_DEVICE_MODE_VACATION, temperature, until=until)

    async def async_get_weekly_schedule(self):
        """Return the last schedule read from the Cube."""
        return {
            "schedule": self.device.programme,
            "write_status": self.coordinator.async_schedule_status(self._serial),
        }

    async def async_set_day_schedule(self, day, periods, dry_run: bool = False) -> dict[str, str]:
        """Send one day's schedule and arrange a delayed configuration read."""
        status = await self.coordinator.async_set_day_schedule(
            self._serial, day, periods, dry_run=dry_run
        )
        return {"day": day, "status": status}

    async def async_configure_boost(self, duration: int, valve_position: int | None = None) -> None:
        """Set Boost duration and optionally the radiator valve opening."""
        def write(cube, device):
            return cube.set_boost_configuration(device, duration, valve_position)

        await self.coordinator.async_write(self._serial, write, refresh_configuration=True)
