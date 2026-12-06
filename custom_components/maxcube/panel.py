"""Room programme editor for the Home Assistant frontend."""

from pathlib import Path

import probatio as pb

from homeassistant.components import panel_custom, websocket_api
from homeassistant.components.http import StaticPathConfig
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .const import DOMAIN

PANEL_PATH = "maxcube-programme"
SCRIPT_URL = f"/{PANEL_PATH}/room-programme.js"


async def async_setup_panel(hass: HomeAssistant, _component: str) -> None:
    """Serve the editor and register its admin-only commands."""
    await hass.http.async_register_static_paths(
        [StaticPathConfig(SCRIPT_URL, str(Path(__file__).with_name("room-programme.js")), False)]
    )
    await panel_custom.async_register_panel(
        hass,
        frontend_url_path=PANEL_PATH,
        webcomponent_name="maxcube-room-programme",
        sidebar_title="MAX!",
        sidebar_icon="mdi:radiator",
        module_url=SCRIPT_URL,
        require_admin=True,
    )
    websocket_api.async_register_command(hass, websocket_cubes)
    websocket_api.async_register_command(hass, websocket_read_rooms)
    websocket_api.async_register_command(hass, websocket_save_programme)


def _coordinator(hass: HomeAssistant, entry_id: str):
    entry = next(
        (entry for entry in hass.config_entries.async_loaded_entries(DOMAIN)
         if entry.entry_id == entry_id),
        None,
    )
    if entry is None:
        raise HomeAssistantError("The MAX! Cube integration is unavailable")
    return entry.runtime_data


@websocket_api.websocket_command({"type": f"{DOMAIN}/cubes"})
@websocket_api.require_admin
def websocket_cubes(hass, connection, msg):
    """List loaded Cube entries without making a network request."""
    connection.send_result(
        msg["id"],
        [
            {"id": entry.entry_id, "name": entry.title}
            for entry in hass.config_entries.async_loaded_entries(DOMAIN)
        ],
    )


@websocket_api.websocket_command(
    {
        pb.Required("type"): f"{DOMAIN}/read_rooms",
        pb.Required("entry_id"): str,
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_read_rooms(hass, connection, msg):
    """Return one editable programme per room and verification for its thermostats."""
    coordinator = _coordinator(hass, msg["entry_id"])
    snapshot = await coordinator.async_read_room_programmes()
    rooms = []
    for room in snapshot.rooms:
        if not room.id:
            continue
        devices = room.thermostats(snapshot.devices.values())
        if not devices:
            continue
        source = next((device for device in devices if device.programme_reported), None)
        programme = source.programme if source is not None else {}
        rooms.append(
            {
                "id": room.id,
                "name": room.name,
                "source": source.serial if source is not None else None,
                "programme": programme,
                "devices": [
                    {
                        "serial": device.serial,
                        "name": device.name,
                        "reported": device.programme_reported,
                        "different_days": [
                            day for day, points in programme.items()
                            if device.programme_reported and device.programme.get(day) != points
                        ],
                        "status": coordinator.async_schedule_status(device.serial),
                    }
                    for device in devices
                ],
            }
        )
    connection.send_result(msg["id"], rooms)


@websocket_api.websocket_command(
    {
        pb.Required("type"): f"{DOMAIN}/save_programme",
        pb.Required("entry_id"): str,
        pb.Required("room_id"): pb.All(int, pb.Range(min=1, max=255)),
        pb.Required("changes"): dict,
        pb.Required("expected"): dict,
        pb.Required("members"): [str],
    }
)
@websocket_api.require_admin
@websocket_api.async_response
async def websocket_save_programme(hass, connection, msg):
    """Validate all requested days before sending the room update."""
    coordinator = _coordinator(hass, msg["entry_id"])
    result = await coordinator.async_set_room_programme(
        msg["room_id"], msg["changes"], msg["expected"], msg["members"]
    )
    connection.send_result(msg["id"], result)
