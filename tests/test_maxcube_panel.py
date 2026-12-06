"""Regression tests for the schemas registered with Home Assistant's WebSocket API."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class MaxCubePanelTest(unittest.TestCase):
    def setUp(self):
        from homeassistant.components import websocket_api

        from custom_components.maxcube.panel import websocket_read_rooms, websocket_save_programme

        hass = SimpleNamespace(data={})
        websocket_api.async_register_command(hass, websocket_read_rooms)
        websocket_api.async_register_command(hass, websocket_save_programme)
        self.handlers = hass.data[websocket_api.DOMAIN]

    def test_read_rooms_accepts_entry_id(self):
        command = "maxcube/read_rooms"
        message = {"id": 1, "type": command, "entry_id": "test-entry"}
        _, schema = self.handlers[command]
        self.assertTrue(callable(schema))
        self.assertEqual(schema(message), message)

    def test_save_programme_accepts_room_and_programme(self):
        command = "maxcube/save_programme"
        message = {
            "id": 2,
            "type": command,
            "entry_id": "test-entry",
            "room_id": 1,
            "changes": {"monday": [{"temp": 20, "until": "24:00"}]},
            "expected": {"monday": [{"temp": 19, "until": "24:00"}]},
            "members": ["test-thermostat"],
        }
        _, schema = self.handlers[command]
        self.assertTrue(callable(schema))
        self.assertEqual(schema(message), message)
