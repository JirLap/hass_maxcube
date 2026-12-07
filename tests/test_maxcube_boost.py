"""Regression tests for Boost confirmation after the Cube accepts a command."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, patch


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class MaxCubeBoostTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from custom_components.maxcube import coordinator

        self.module = coordinator
        self.head = SimpleNamespace(mode=0, reported=True)
        self.wall = SimpleNamespace(mode=0, reported=True)
        self.targets = {"head": "Radiator", "wall": "Wall thermostat"}
        self.verification = object()
        self.clock = 0
        self.coordinator = SimpleNamespace(
            _closing=False,
            _boost_verifications={1: self.verification},
            hass=SimpleNamespace(loop=SimpleNamespace(time=lambda: self.clock)),
            last_update_success=True,
            data=SimpleNamespace(devices={"head": self.head, "wall": self.wall}),
            async_refresh=AsyncMock(),
        )

        async def advance_clock(delay):
            self.clock += delay

        self.enterContext(patch.object(coordinator, "sleep", side_effect=advance_clock))

    async def verify_boost(self):
        await self.module.MaxCubeCoordinator._async_verify_boost(
            self.coordinator, 1, self.verification, self.targets
        )

    async def test_waits_until_both_devices_report_boost(self):
        def update():
            if self.coordinator.async_refresh.await_count == 1:
                self.wall.mode = self.module.MAX_DEVICE_MODE_BOOST
            else:
                self.wall.reported = False
                self.head.mode = self.module.MAX_DEVICE_MODE_BOOST

        self.coordinator.async_refresh.side_effect = update
        await self.verify_boost()
        self.assertEqual(self.coordinator.async_refresh.await_count, 2)

    async def test_one_missing_device_is_not_success(self):
        self.wall.mode = self.module.MAX_DEVICE_MODE_BOOST
        with self.assertRaises(self.module.HomeAssistantError) as raised:
            await self.verify_boost()
        self.assertEqual(raised.exception.translation_key, "boost_unconfirmed")
        self.assertEqual(raised.exception.translation_placeholders, {"devices": "Radiator"})
        self.assertEqual(self.clock, self.module.BOOST_READBACK_WINDOW)

    async def test_new_mode_command_stops_verification(self):
        def supersede():
            self.coordinator._boost_verifications.clear()

        self.coordinator.async_refresh.side_effect = supersede
        await self.verify_boost()
        self.coordinator.async_refresh.assert_awaited_once()
