"""Support for the MAX! Cube LAN Gateway."""

from asyncio import CancelledError

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.typing import ConfigType
from homeassistant.setup import async_when_setup

from .actions import async_register_actions
from .const import DOMAIN
from .coordinator import MaxCubeCoordinator
from .entity import cube_device_info
from .panel import async_setup_panel

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
PLATFORMS = [Platform.BINARY_SENSOR, Platform.CLIMATE, Platform.NUMBER, Platform.SENSOR]
type MaxCubeConfigEntry = ConfigEntry[MaxCubeCoordinator]


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Make MAX! Cube actions available."""
    async_register_actions(hass)
    async_when_setup(hass, "frontend", async_setup_panel)
    return True


async def async_setup_entry(hass: HomeAssistant, entry: MaxCubeConfigEntry) -> bool:
    """Connect to one Cube and start polling it."""
    coordinator = MaxCubeCoordinator(hass, entry)
    try:
        await coordinator.async_config_entry_first_refresh()
        entry.runtime_data = coordinator
        gateway = dr.async_get(hass).async_get_or_create(
            config_entry_id=entry.entry_id, **cube_device_info(coordinator)
        )
        coordinator.gateway_device_id = gateway.id
        await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    except (Exception, CancelledError):
        await coordinator.async_close()
        raise

    entry.async_on_unload(entry.add_update_listener(_async_reload_entry))
    return True


async def _async_reload_entry(hass: HomeAssistant, entry: ConfigEntry) -> None:
    """Apply changes to the polling options."""
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: MaxCubeConfigEntry) -> bool:
    """Stop polling and close the Cube connection."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False

    await entry.runtime_data.async_close()
    return True
