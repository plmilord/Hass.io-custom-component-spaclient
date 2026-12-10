"""End-to-end coverage of the spa client against the bwa module emulator.

Run with a Python 3.11+ interpreter: python -m unittest discover -s tests -v
No Home Assistant instance or spa is needed.
"""
import asyncio
from datetime import time
import importlib.util
import logging
from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent))

import fake_spa  # noqa: E402
from test_spaclient import spa_module  # noqa: E402

SETUP_REQUESTS = (
    "send_additional_information_request",
    "send_configuration_request",
    "send_fault_log_request",
    "send_filter_cycles_request",
    "send_gfci_test_request",
    "send_information_request",
    "send_module_identification_request",
    "send_preferences_request",
)


def load_switch_platform():
    """Load the real switch.py with minimal Home Assistant stand-ins."""
    package = types.ModuleType("spa_switch_package")
    package.__path__ = []

    class SpaClientDevice:
        def __init__(self, spaclient, config_entry):
            self._spaclient = spaclient

    package.SpaClientDevice = SpaClientDevice
    const = types.ModuleType("spa_switch_package.const")
    const._LOGGER = logging.getLogger("spaclient_switch_test")
    const.DOMAIN, const.ICONS, const.SPA = "spaclient", {}, "spa"
    components = types.ModuleType("homeassistant.components")
    switch = types.ModuleType("homeassistant.components.switch")
    switch.SwitchEntity = object
    sys.modules.update({
        "spa_switch_package": package,
        "spa_switch_package.const": const,
        "homeassistant.components": components,
        "homeassistant.components.switch": switch,
    })
    source = Path(spa_module.__file__).parent / "switch.py"
    spec = importlib.util.spec_from_file_location("spa_switch_package.switch", source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


switch_platform = load_switch_platform()


class FakeSpaTests(unittest.IsolatedAsyncioTestCase):
    celsius = False
    pump_speeds = 2

    async def asyncSetUp(self):
        self.fake = fake_spa.FakeSpa(celsius=self.celsius, pump_speeds=self.pump_speeds)
        self.server = await self.fake.serve("127.0.0.1", 0)
        port = self.server.sockets[0].getsockname()[1]
        real_open_connection = asyncio.open_connection

        async def emulator_connection(host, requested_port, **kwargs):
            self.assertEqual(requested_port, fake_spa.PORT)
            return await real_open_connection("127.0.0.1", port, **kwargs)

        self.patch = patch.object(spa_module.asyncio, "open_connection", emulator_connection)
        self.patch.start()
        self.spa = spa_module.spaclient("127.0.0.1")
        self.tasks = []

    async def asyncTearDown(self):
        for task in self.tasks:
            task.cancel()
        await asyncio.gather(*self.tasks, return_exceptions=True)
        await self.spa.close()
        await self.fake.close(self.server)
        self.patch.stop()

    async def set_up_like_home_assistant(self):
        """Same sequence as async_setup_entry."""
        self.assertTrue(await self.spa.validate_connection())
        for request in SETUP_REQUESTS:
            await getattr(self.spa, request)()
        self.tasks.append(asyncio.create_task(self.spa.read_all_msg()))

    async def wait_until(self, condition):
        async with asyncio.timeout(3):
            while not condition():
                await asyncio.sleep(0.02)


class SetupTests(FakeSpaTests):
    async def test_setup_reads_every_message(self):
        await self.set_up_like_home_assistant()
        spa = self.spa
        self.assertTrue(spa.get_gateway_status())
        self.assertEqual(spa.get_model_name(), "BP2100G1")
        self.assertEqual(spa.get_ssid(), "M100_201 V47.0")
        self.assertEqual(spa.get_macaddr(), "00:15:27:aa:bb:cc")
        self.assertEqual(spa.temp_scale, "Fahrenheit")
        self.assertEqual(spa.get_current_temp(), 96)
        self.assertEqual(spa.get_set_temp(), 100)
        self.assertEqual(spa.get_temp_range(), "High")
        self.assertEqual((spa.get_high_range_min(), spa.get_high_range_max()), (80, 104))
        self.assertEqual((spa.get_low_range_min(), spa.get_low_range_max()), (80, 99))
        self.assertEqual(spa.get_fault_log_msg_code(), 16)
        self.assertEqual(spa.gfci_test_result, 1)
        self.assertEqual(spa.pref_temp_scale, "Fahrenheit")

    async def test_setup_detects_all_equipment(self):
        await self.set_up_like_home_assistant()
        spa = self.spa
        self.assertEqual(spa.get_pump_list(), [2, 2, 2, 2, 2, 2])
        self.assertEqual(spa.get_light_list(), [1, 1])
        self.assertEqual(spa.get_circ_pump_list(), [1])
        self.assertEqual(spa.get_blower_list(), [1])
        self.assertEqual(spa.get_mister_list(), [1])
        self.assertEqual(spa.get_aux_list(), [1, 1])

    async def test_setup_reads_filter_cycles(self):
        await self.set_up_like_home_assistant()
        spa = self.spa
        self.assertEqual((spa.get_filter_begins_hour(1), spa.get_filter_begins_minute(1)), (20, 0))
        self.assertEqual((spa.get_filter_runs_hour(1), spa.get_filter_runs_minute(1)), (2, 0))
        self.assertEqual(spa.get_filter2_enabled(), 1)
        self.assertEqual((spa.get_filter_begins_hour(2), spa.get_filter_begins_minute(2)), (8, 0))
        self.assertEqual((spa.get_filter_runs_hour(2), spa.get_filter_runs_minute(2)), (1, 0))


class CelsiusSetupTests(FakeSpaTests):
    celsius = True

    async def test_temperatures_are_in_half_degrees(self):
        await self.set_up_like_home_assistant()
        self.assertEqual(self.spa.temp_scale, "Celsius")
        self.assertEqual(self.spa.get_current_temp(), 72)  # 36 °C
        self.assertEqual(self.spa.get_set_temp(), 76)  # 38 °C


class CommandTests(FakeSpaTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()

    async def test_light_turns_on_and_off(self):
        self.spa.set_light(1, True)
        await self.wait_until(lambda: self.fake.lights[0])
        self.spa.set_light(1, False)
        await self.wait_until(lambda: not self.fake.lights[0])
        await self.wait_until(lambda: self.spa.get_light(1) is False)

    async def test_pump_and_blower_commands(self):
        self.spa.set_pump(2, "Low")
        self.spa.set_blower("On")
        await self.wait_until(lambda: self.fake.pumps[1] == 1 and self.fake.blower)

    async def test_changes_made_at_the_spa_reach_the_client(self):
        # As if someone pressed the buttons on the spa's panel
        self.fake.pumps[5] = 2
        self.fake.lights[1] = True
        self.fake.mister = True
        await self.wait_until(lambda: self.spa.get_pump(6) == "High")
        self.assertTrue(self.spa.get_light(2))
        self.assertEqual(self.spa.get_mister(), "On")

    async def test_auxiliary_reports_off_and_on(self):
        self.assertEqual(self.spa.get_aux(1), "Off")
        self.assertEqual(self.spa.get_aux(2), "Off")
        # As if someone turned Aux 2 on at the spa's panel
        self.fake.aux[1] = True
        await self.wait_until(lambda: self.spa.get_aux(2) == "On")
        self.assertEqual(self.spa.get_aux(1), "Off")

    async def test_auxiliary_on_twice_stays_on(self):
        self.spa.set_aux(1, "On")
        await self.wait_until(lambda: self.fake.aux[0])
        await self.wait_until(lambda: self.spa.status_chunk_array[3 + 15] & 0x08)
        # Already on: a second "on" must not send a toggle that turns it off
        self.spa.set_aux(1, "On")
        await asyncio.sleep(0.3)
        self.assertTrue(self.fake.aux[0])
        self.spa.set_aux(1, "Off")
        await self.wait_until(lambda: not self.fake.aux[0])

    async def test_set_temperature(self):
        await self.spa.set_temperature(102)
        await self.wait_until(lambda: self.fake.set_temp == 102)
        await self.wait_until(lambda: self.spa.get_set_temp() == 102)

    async def test_heat_mode_and_temperature_range(self):
        self.spa.set_heat_mode("Rest")
        self.spa.set_temp_range("Low")
        await self.wait_until(lambda: self.fake.heat_mode == 1 and self.fake.temp_range == 0)

    async def test_filter_cycle_times(self):
        self.spa.set_filter_cycle_begins_time(1, time(21, 30))
        await self.wait_until(lambda: self.fake.filter_cycles[:2] == [21, 30])
        self.spa.set_filter2_enabled(0)
        await self.wait_until(lambda: self.fake.filter_cycles[4] == 8)


class PumpSwitchTests:
    """Drives the real SpaPump switch; mixed into one class per pump type."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()
        self.pump = switch_platform.SpaPump(1, self.spa, None)

    async def wait_for_pump_status(self, value):
        """Wait until the status frame the client last read shows pump 1 at value."""
        await self.wait_until(lambda: self.spa.status_chunk_array[3 + 11] & 0x03 == value)

    async def test_switch_turns_off_from_high_speed(self):
        self.fake.pumps[0] = 2
        await self.wait_for_pump_status(2)
        self.assertEqual(self.spa.get_pump(1), "High")
        await self.pump.async_turn_off()
        await self.wait_until(lambda: self.fake.pumps[0] == 0)
        await self.wait_for_pump_status(0)
        self.assertFalse(self.pump.is_on)


class TwoSpeedPumpTests(PumpSwitchTests, FakeSpaTests):
    pump_speeds = 2

    async def test_detected_as_two_speed(self):
        self.assertEqual(self.spa.get_pump_list(), [2] * 6)

    async def test_switch_turns_on_at_low_speed(self):
        await self.pump.async_turn_on()
        await self.wait_until(lambda: self.fake.pumps[0] == 1)
        await self.wait_for_pump_status(1)
        self.assertEqual(self.spa.get_pump(1), "Low")
        self.assertTrue(self.pump.is_on)

    async def test_switch_off_at_low_speed_moves_to_high(self):
        # Intended: the switch is also how the speed is changed
        self.fake.pumps[0] = 1
        await self.wait_for_pump_status(1)
        await self.pump.async_turn_off()
        await self.wait_until(lambda: self.fake.pumps[0] == 2)
        await self.wait_for_pump_status(2)
        self.assertTrue(self.pump.is_on)
        await self.pump.async_turn_off()
        await self.wait_until(lambda: self.fake.pumps[0] == 0)
        await self.wait_for_pump_status(0)
        self.assertFalse(self.pump.is_on)


class SingleSpeedPumpTests(PumpSwitchTests, FakeSpaTests):
    pump_speeds = 1

    async def test_detected_as_single_speed(self):
        self.assertEqual(self.spa.get_pump_list(), [1] * 6)

    async def test_switch_turns_on_at_high_speed(self):
        await self.pump.async_turn_on()
        await self.wait_until(lambda: self.fake.pumps[0] == 2)
        await self.wait_for_pump_status(2)
        self.assertEqual(self.spa.get_pump(1), "High")
        self.assertTrue(self.pump.is_on)

if __name__ == "__main__":
    unittest.main(verbosity=2)
