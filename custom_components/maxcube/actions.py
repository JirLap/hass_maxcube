"""Home Assistant actions for schedules stored on a MAX! device."""

import voluptuous as vol

from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, SupportsResponse
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_platform_entity_service

from .const import DOMAIN
from .maxcube_api.cube import BOOST_DURATIONS, DAYS


def async_register_actions(hass: HomeAssistant) -> None:
    """Register actions for the thermostat platform."""
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "get_weekly_schedule",
        entity_domain=Platform.CLIMATE,
        schema=None,
        func="async_get_weekly_schedule",
        supports_response=SupportsResponse.ONLY,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "set_day_schedule",
        entity_domain=Platform.CLIMATE,
        schema={
            vol.Required("day"): vol.In(DAYS),
            vol.Required("periods"): [
                {vol.Required("temp"): vol.Coerce(float), vol.Required("until"): cv.string}
            ],
            vol.Optional("dry_run", default=False): cv.boolean,
        },
        func="async_set_day_schedule",
        supports_response=SupportsResponse.OPTIONAL,
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "set_holiday",
        entity_domain=Platform.CLIMATE,
        schema={
            vol.Required("temperature"): vol.Coerce(float),
            vol.Required("until"): cv.datetime,
        },
        func="async_set_holiday",
    )
    async_register_platform_entity_service(
        hass,
        DOMAIN,
        "configure_boost",
        entity_domain=Platform.CLIMATE,
        schema={
            vol.Required("duration"): vol.All(
                vol.Coerce(float), vol.In(BOOST_DURATIONS), vol.Coerce(int)
            ),
            vol.Optional("valve_position"): vol.In(range(0, 101, 5)),
        },
        func="async_configure_boost",
    )
