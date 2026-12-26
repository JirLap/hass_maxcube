"""Regression tests for readback after the Cube accepts a climate command."""

from importlib.util import find_spec
from types import SimpleNamespace
import unittest
from unittest.mock import AsyncMock, Mock, patch


@unittest.skipUnless(find_spec("homeassistant"), "Requires Home Assistant")
class MaxCubeModeReadbackTest(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from custom_components.maxcube import coordinator

        self.module = coordinator
        self.head = SimpleNamespace(mode=0, reported=True, target_temperature=22)
        self.wall = SimpleNamespace(mode=0, reported=True, target_temperature=22)
        self.targets = {"head": "Radiator", "wall": "Wall thermostat"}
        self.verification = object()
        self.clock = 0
        self.coordinator = SimpleNamespace(
            _closing=False,
            _mode_verifications={1: self.verification},
            _cancel_valve_readback=None,
            _valve_readback_until=120,
            hass=SimpleNamespace(loop=SimpleNamespace(time=lambda: self.clock)),
            last_update_success=True,
            data=SimpleNamespace(devices={"head": self.head, "wall": self.wall}),
            async_refresh=AsyncMock(),
        )

        async def advance_clock(delay):
            self.clock += delay

        self.enterContext(patch.object(coordinator, "sleep", side_effect=advance_clock))

    async def verify_boost(self):
        await self.module.MaxCubeCoordinator._async_verify_mode(
            self.coordinator, 1, self.verification, self.targets, self.module.MAX_DEVICE_MODE_BOOST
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
        self.assertEqual(self.clock, self.module.MODE_READBACK_WINDOW)

    async def test_new_mode_command_stops_verification(self):
        def supersede():
            self.coordinator._mode_verifications.clear()

        self.coordinator.async_refresh.side_effect = supersede
        await self.verify_boost()
        self.coordinator.async_refresh.assert_awaited_once()

    async def test_manual_mode_alone_does_not_confirm_off(self):
        self.wall.mode = self.head.mode = self.module.MAX_DEVICE_MODE_MANUAL
        self.wall.target_temperature = self.module.OFF_TEMPERATURE

        def update():
            if self.coordinator.async_refresh.await_count == 2:
                self.head.target_temperature = self.module.OFF_TEMPERATURE

        self.coordinator.async_refresh.side_effect = update
        await self.module.MaxCubeCoordinator._async_verify_mode(
            self.coordinator, 1, self.verification, self.targets,
            self.module.MAX_DEVICE_MODE_MANUAL, self.module.OFF_TEMPERATURE,
        )
        self.assertEqual(self.coordinator.async_refresh.await_count, 2)

    async def test_late_valve_readbacks_share_one_timer_per_cube(self):
        coordinator = self.coordinator
        cls = self.module.MaxCubeCoordinator
        coordinator._schedule_valve_readback = lambda: cls._schedule_valve_readback(coordinator)
        coordinator._async_read_valves = Mock()
        with patch.object(self.module, "async_call_later", return_value=Mock()) as later:
            coordinator._schedule_valve_readback()
            coordinator._schedule_valve_readback()
            later.assert_called_once_with(
                coordinator.hass, self.module.VALVE_READBACK_INTERVAL, coordinator._async_read_valves
            )
            self.clock = 30
            await cls._async_read_valves(coordinator, None)
            coordinator.async_refresh.assert_awaited_once()
            self.assertEqual(later.call_count, 2)
            self.clock = coordinator._valve_readback_until
            await cls._async_read_valves(coordinator, None)
            self.assertEqual(coordinator.async_refresh.await_count, 2)
            self.assertEqual(later.call_count, 2)
