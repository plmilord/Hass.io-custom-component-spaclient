"""End-to-end coverage of the spa client against the bwa module emulator.

Run with a Python 3.11+ interpreter: python -m unittest discover -s tests -v
No Home Assistant instance or spa is needed.
"""
import asyncio
from datetime import time
import importlib.util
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


def load_platform(platform, package_name, ha_modules):
    """Load a real platform module with minimal Home Assistant stand-ins."""
    package = types.ModuleType(package_name)
    package.__path__ = []

    class SpaClientDevice:
        def __init__(self, spaclient, config_entry):
            self._spaclient = spaclient

    package.SpaClientDevice = SpaClientDevice
    # The real constants: const.py only needs the standard library
    const_spec = importlib.util.spec_from_file_location(
        package_name + ".const", Path(spa_module.__file__).parent / "const.py"
    )
    const = importlib.util.module_from_spec(const_spec)
    const_spec.loader.exec_module(const)
    sys.modules.update({package_name: package, package_name + ".const": const})
    sys.modules.setdefault("homeassistant.components", types.ModuleType("homeassistant.components"))
    ha_const = sys.modules["homeassistant.const"]
    ha_const.ATTR_TEMPERATURE = "temperature"
    ha_const.PRECISION_HALVES, ha_const.PRECISION_WHOLE = 0.5, 1.0
    sys.modules.update(ha_modules)
    source = Path(spa_module.__file__).parent / (platform + ".py")
    spec = importlib.util.spec_from_file_location(package_name + "." + platform, source)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


def load_switch_platform():
    switch = types.ModuleType("homeassistant.components.switch")
    switch.SwitchEntity = object
    return load_platform("switch", "spa_switch_package", {"homeassistant.components.switch": switch})


def load_climate_platform(native_api):
    """native_api: Home Assistant 2026.11+ (native_* temperature properties)."""
    climate = types.ModuleType("homeassistant.components.climate")
    climate.ClimateEntity = type("ClimateEntity", (), {"native_temperature_unit": None} if native_api else {})
    climate.ClimateEntityFeature = types.SimpleNamespace(TARGET_TEMPERATURE=1, TURN_ON=128, TURN_OFF=256)
    climate.HVACAction = types.SimpleNamespace(HEATING="heating", IDLE="idle", OFF="off")
    climate.HVACMode = types.SimpleNamespace(AUTO="auto", HEAT="heat", OFF="off")
    name = "spa_climate_package" + ("" if native_api else "_legacy")
    return load_platform("climate", name, {"homeassistant.components.climate": climate})


def load_sensor_platform():
    sensor = types.ModuleType("homeassistant.components.sensor")
    sensor.SensorEntity = object
    return load_platform("sensor", "spa_sensor_package", {"homeassistant.components.sensor": sensor})


def load_button_platform():
    button = types.ModuleType("homeassistant.components.button")
    button.ButtonEntity = object
    return load_platform("button", "spa_button_package", {"homeassistant.components.button": button})


switch_platform = load_switch_platform()
button_platform = load_button_platform()
sensor_platform = load_sensor_platform()
climate_platform = load_climate_platform(native_api=True)
legacy_climate_platform = load_climate_platform(native_api=False)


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
        # An idle spa: no heating and no filter cycle, so nothing runs pump 1 on its own
        self.fake.clock = lambda: 600
        self.fake.set_temp = self.fake.current_temp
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

class PushUpdateTests(FakeSpaTests):
    """Entities are updated by the spa's messages instead of being polled."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.fake.clock = lambda: 600  # a frozen clock: status frames only change on purpose
        self.fake.set_temp = self.fake.current_temp  # no heating either
        await self.set_up_like_home_assistant()
        self.updates = []
        self.remove_listener = self.spa.add_listener(
            lambda: self.updates.append((self.spa.get_gateway_status(), self.spa.get_pump(1), self.spa.get_light(1)))
        )

    async def test_change_at_the_spa_updates_entities(self):
        self.fake.lights[0] = True
        await self.wait_until(lambda: (True, "Off", True) in self.updates)

    async def test_identical_status_does_not_update_entities(self):
        await asyncio.sleep(1.2)  # let a status frame with the settled state go by
        self.updates.clear()
        await asyncio.sleep(2.2)  # two more identical status frames
        self.assertEqual(self.updates, [])

    async def test_command_shows_new_state_right_away(self):
        self.spa.set_pump(1, "Low")
        await asyncio.sleep(0)
        # Before the spa even answered, entities saw the optimistic state
        self.assertEqual(self.updates[0], (True, "Low", False))

    async def test_disconnect_updates_entities_once(self):
        for writer in list(self.fake.writers):
            writer.close()
        await self.wait_until(lambda: not self.spa.get_gateway_status())
        await self.spa.close()
        self.assertEqual([update for update in self.updates if not update[0]], [(False, "Off", False)])

    async def test_removed_listener_is_not_called(self):
        self.remove_listener()
        self.fake.lights[0] = True
        await self.wait_until(lambda: self.spa.get_light(1))
        self.assertEqual(self.updates, [])

    async def test_failing_listener_does_not_stop_the_reader(self):
        def broken():
            raise RuntimeError("entity bug")

        self.spa.add_listener(broken)
        with self.assertLogs("spaclient_transport_test", level="ERROR"):
            self.fake.lights[0] = True
            await self.wait_until(lambda: (True, "Off", True) in self.updates)
        self.fake.pumps[0] = 2
        await self.wait_until(lambda: (True, "High", True) in self.updates)


class FilterCycleEndTests(unittest.TestCase):
    def ends(self, begins, runs):
        spa = spa_module.spaclient("127.0.0.1")
        spa.filter_1_begins_hour, spa.filter_1_begins_minute = begins
        spa.filter_1_runs_hour, spa.filter_1_runs_minute = runs
        return spa.get_filter_ends(1)

    def test_minutes_carry_into_the_hour(self):
        self.assertEqual(self.ends((20, 45), (1, 30)), "22:15")

    def test_wraps_past_midnight(self):
        self.assertEqual(self.ends((22, 0), (3, 0)), "01:00")
        self.assertEqual(self.ends((23, 30), (0, 45)), "00:15")

    def test_second_cycle(self):
        spa = spa_module.spaclient("127.0.0.1")
        spa.filter_2_begins_hour, spa.filter_2_begins_minute = 8, 50
        spa.filter_2_runs_hour, spa.filter_2_runs_minute = 0, 15
        self.assertEqual(spa.get_filter_ends(2), "09:05")


class FilterCycleStepTests(FakeSpaTests):
    """Filter cycles are sent in the 15-minute steps of the spa's panel (issue #63)."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()

    async def sent(self, set_value, filter_num, value):
        """Set a filter cycle time and return the 4 bytes of that cycle the spa received."""
        set_value(filter_num, time(*value))
        spa = self.spa
        expected = [
            spa.filter_1_begins_hour, spa.filter_1_begins_minute, spa.filter_1_runs_hour, spa.filter_1_runs_minute,
            spa.filter_2_enabled << 7 | spa.filter_2_begins_hour, spa.filter_2_begins_minute,
            spa.filter_2_runs_hour, spa.filter_2_runs_minute,
        ]
        await self.wait_until(lambda: self.fake.filter_cycles == expected)
        offset = 0 if filter_num == 1 else 4
        return self.fake.filter_cycles[offset:offset + 4]

    async def test_begins_rounds_to_the_nearest_15_minutes(self):
        begins = self.spa.set_filter_cycle_begins_time
        self.assertEqual((await self.sent(begins, 1, (7, 18)))[:2], [7, 15])
        self.assertEqual((await self.sent(begins, 1, (7, 23)))[:2], [7, 30])
        self.assertEqual((await self.sent(begins, 1, (23, 53)))[:2], [0, 0])
        self.assertEqual(self.spa.get_filter_begins(1), "00:00")

    async def test_runs_rounds_and_stays_under_24_hours(self):
        runs = self.spa.set_filter_cycle_runs_time
        self.assertEqual((await self.sent(runs, 1, (2, 7)))[2:], [2, 0])
        self.assertEqual((await self.sent(runs, 1, (2, 8)))[2:], [2, 15])
        self.assertEqual((await self.sent(runs, 1, (23, 55)))[2:], [23, 45])

    async def test_cycle_2_keeps_its_enable_bit(self):
        cycle = await self.sent(self.spa.set_filter_cycle_begins_time, 2, (9, 10))
        self.assertEqual(cycle[:2], [0x80 | 9, 15])


class LastKnownFaultTests(FakeSpaTests):
    async def fault(self, entries, code):
        self.fake.fault_log = (entries, code)
        await self.set_up_like_home_assistant()
        return sensor_platform.SpaFaultLog(self.spa, None).native_value

    async def test_known_code(self):
        self.assertEqual(await self.fault(3, 26), "Sensors are out of sync -- Call for service")

    async def test_suction_blockage(self):
        self.assertEqual(await self.fault(1, 33), "Safety trip - Pump suction blockage")

    async def test_unknown_code_is_shown(self):
        self.assertEqual(await self.fault(1, 99), "Unknown fault (code 99)")

    async def test_empty_fault_log(self):
        self.assertIsNone(await self.fault(0, 0))


class StopPumpsButtonTests(FakeSpaTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        # An idle spa: nothing needs pump 1 once the other pumps stop
        self.fake.clock = lambda: 600
        self.fake.set_temp = self.fake.current_temp
        await self.set_up_like_home_assistant()
        self.button = button_platform.StopPumps(self.spa, None)

    async def test_press_stops_every_pump(self):
        self.fake.pumps[1], self.fake.pumps[3] = 2, 1
        await self.wait_until(lambda: self.spa.get_pump(2) == "High" and self.spa.get_pump(1) == "Low")
        await self.button.async_press()
        await self.wait_until(lambda: self.fake.pumps == [0] * 6)
        await self.wait_until(lambda: [self.spa.get_pump(n) for n in range(1, 7)] == ["Off"] * 6)

    async def test_press_twice_keeps_them_off(self):
        await self.button.async_press()
        await self.button.async_press()
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.pumps, [0] * 6)


class BackgroundTaskTests(FakeSpaTests):
    """An unexpected error must not stop the reader or the keep-alive for good."""

    async def test_reader_survives_an_unexpected_error(self):
        await self.set_up_like_home_assistant()
        process = self.spa._process_message
        failures = []

        def fail_once(chunk):
            if not failures:
                failures.append(chunk)
                raise RuntimeError("parser bug")
            return process(chunk)

        self.spa._process_message = fail_once
        with self.assertLogs("spaclient_transport_test", level="ERROR"):
            self.fake.lights[0] = True
            await self.wait_until(lambda: failures)
        await self.wait_until(lambda: self.spa.get_light(1))

    async def test_keep_alive_survives_an_unexpected_error(self):
        self.assertTrue(await self.spa.validate_connection())

        async def broken_request():
            raise RuntimeError("request bug")

        self.spa.send_fault_log_request = broken_request
        keep_alive = asyncio.create_task(self.spa.keep_alive_call())
        self.tasks.append(keep_alive)
        with self.assertLogs("spaclient_transport_test", level="ERROR"):
            await asyncio.sleep(0.1)
        self.assertFalse(keep_alive.done())


class StatusDecodingTests(unittest.TestCase):
    """Status bytes as documented by the protocol wiki, pybalboa and bwa, not by our own emulator."""

    def parse(self, **values):
        payload = bytearray(27)
        payload[2], payload[20] = 100, 100
        for index, value in values.items():
            payload[int(index[1:])] = value
        spa = spa_module.spaclient("127.0.0.1")
        spa.parse_status_update(payload)
        return spa

    def test_light_2_is_bits_2_and_3(self):
        spa = self.parse(b14=0x0C)
        self.assertEqual((spa.get_light(1), spa.get_light(2)), (False, True))
        spa = self.parse(b14=0x03)
        self.assertEqual((spa.get_light(1), spa.get_light(2)), (True, False))

    def test_pump_6_is_bits_2_and_3(self):
        spa = self.parse(b12=0x08)
        self.assertEqual((spa.get_pump(5), spa.get_pump(6)), ("Off", "High"))
        spa = self.parse(b12=0x01)
        self.assertEqual((spa.get_pump(5), spa.get_pump(6)), ("Low", "Off"))

    def test_heat_mode_values(self):
        self.assertEqual(self.parse(b5=0).get_heat_mode(), "Ready")
        self.assertEqual(self.parse(b5=1).get_heat_mode(), "Rest")
        self.assertEqual(self.parse(b5=2).get_heat_mode(), "Ready in Rest")
        # The wiki documents 3 for Ready in Rest; other bits must not break decoding
        self.assertEqual(self.parse(b5=3).get_heat_mode(), "Ready in Rest")
        self.assertEqual(self.parse(b5=0x81).get_heat_mode(), "Rest")


class HeatModeSwitchTests(FakeSpaTests):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()
        self.switch = switch_platform.HeatMode(self.spa, None)

    async def ready_in_rest(self):
        self.fake.heat_mode = 2
        await self.wait_until(lambda: self.spa.get_heat_mode() == "Ready in Rest")

    async def test_turn_on_from_ready_in_rest_goes_to_ready(self):
        await self.ready_in_rest()
        await self.switch.async_turn_on()
        await self.wait_until(lambda: self.fake.heat_mode == 0)
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.heat_mode, 0)
        await self.wait_until(lambda: self.spa.get_heat_mode() == "Ready")

    async def test_turn_off_from_ready_in_rest_goes_to_rest(self):
        await self.ready_in_rest()
        await self.switch.async_turn_off()
        await self.wait_until(lambda: self.fake.heat_mode == 1)
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.heat_mode, 1)

    async def test_turn_off_and_on_from_ready(self):
        await self.switch.async_turn_off()
        await self.wait_until(lambda: self.spa.get_heat_mode() == "Rest")
        await self.switch.async_turn_on()
        await self.wait_until(lambda: self.spa.get_heat_mode() == "Ready")


def home_assistant(unit):
    return types.SimpleNamespace(config=types.SimpleNamespace(units=types.SimpleNamespace(temperature_unit=unit)))


class ThermostatTests(FakeSpaTests):
    """Spa set to Fahrenheit: native values are the spa's own."""

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()
        self.thermostat = climate_platform.SpaThermostat(self.spa, None)
        self.thermostat.hass = home_assistant("C")

    async def test_hvac_mode_is_the_heat_mode(self):
        for heat_mode, hvac_mode in ((0, "heat"), (1, "off"), (2, "auto")):
            self.fake.heat_mode = heat_mode
            await self.wait_until(lambda: self.thermostat.hvac_mode == hvac_mode)

    async def test_set_hvac_mode_off_and_heat(self):
        await self.thermostat.async_set_hvac_mode("off")
        await self.wait_until(lambda: self.fake.heat_mode == 1)
        await self.wait_until(lambda: self.thermostat.hvac_mode == "off")
        await self.thermostat.async_set_hvac_mode("heat")
        await self.wait_until(lambda: self.fake.heat_mode == 0)
        await self.wait_until(lambda: self.thermostat.hvac_mode == "heat")

    async def test_set_hvac_mode_from_ready_in_rest(self):
        self.fake.heat_mode = 2
        await self.wait_until(lambda: self.thermostat.hvac_mode == "auto")
        await self.thermostat.async_set_hvac_mode("heat")  # two toggles: Rest, then Ready
        await self.wait_until(lambda: self.fake.heat_mode == 0)
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.heat_mode, 0)

    async def test_turn_off_and_on(self):
        self.assertEqual(self.thermostat.supported_features, 1 | 128 | 256)
        await self.thermostat.async_turn_off()
        await self.wait_until(lambda: self.fake.heat_mode == 1)
        await self.thermostat.async_turn_on()
        await self.wait_until(lambda: self.fake.heat_mode == 0)

    async def test_turn_on_from_ready_in_rest(self):
        self.fake.heat_mode = 2
        await self.wait_until(lambda: self.thermostat.hvac_mode == "auto")
        await self.thermostat.async_turn_on()
        await self.wait_until(lambda: self.fake.heat_mode == 0)

    async def test_set_hvac_mode_auto_is_ignored(self):
        await self.thermostat.async_set_hvac_mode("auto")
        await asyncio.sleep(0.3)
        self.assertEqual(self.fake.heat_mode, 0)

    async def test_rest_without_heating_is_off(self):
        self.fake.set_temp = self.fake.current_temp
        self.fake.clock = lambda: 600  # outside the filter cycles: Rest does not heat
        self.fake.heat_mode = 1
        await self.wait_until(lambda: self.thermostat.hvac_action == "off")

    async def test_heat_waiting_is_idle(self):
        self.fake.set_temp = self.fake.current_temp
        self.fake.heat_waiting = True
        await self.wait_until(lambda: self.spa.get_heating() == 2)
        self.assertEqual(self.thermostat.hvac_action, "idle")
        self.fake.heat_waiting = False
        self.fake.set_temp = self.fake.current_temp + 4
        await self.wait_until(lambda: self.spa.get_heating() == 1)
        self.assertEqual(self.thermostat.hvac_action, "heating")

    async def test_native_values_in_fahrenheit(self):
        thermostat = self.thermostat
        self.assertEqual(thermostat.native_temperature_unit, "F")
        self.assertEqual(thermostat.native_current_temperature, 96)
        self.assertEqual(thermostat.native_target_temperature, 100)
        self.assertEqual((thermostat.min_temp, thermostat.max_temp), (80, 104))  # high range

    async def test_set_temperature_rounds_half_up(self):
        await self.thermostat.async_set_temperature(temperature=101.5)
        await self.wait_until(lambda: self.fake.set_temp == 102)

    async def test_display_precision_and_step_follow_home_assistant(self):
        self.assertEqual((self.thermostat.precision, self.thermostat.target_temperature_step), (0.5, 0.5))
        self.thermostat.hass = home_assistant("F")
        self.assertEqual((self.thermostat.precision, self.thermostat.target_temperature_step), (1.0, 1))

    async def test_uses_native_api_only_when_available(self):
        self.assertTrue(climate_platform.NATIVE_TEMPERATURE_API)
        self.assertNotIn("temperature_unit", vars(climate_platform.SpaThermostat))
        self.assertFalse(legacy_climate_platform.NATIVE_TEMPERATURE_API)
        legacy = legacy_climate_platform.SpaThermostat(self.spa, None)
        self.assertEqual(legacy.temperature_unit, "F")
        self.assertEqual(legacy.current_temperature, 96)
        self.assertEqual(legacy.target_temperature, 100)


class CelsiusThermostatTests(FakeSpaTests):
    """Spa set to Celsius: the spa counts in half degrees."""

    celsius = True

    async def asyncSetUp(self):
        await super().asyncSetUp()
        await self.set_up_like_home_assistant()
        self.thermostat = climate_platform.SpaThermostat(self.spa, None)
        self.thermostat.hass = home_assistant("C")

    async def test_native_values_in_celsius(self):
        thermostat = self.thermostat
        self.assertEqual(thermostat.native_temperature_unit, "C")
        self.assertEqual(thermostat.native_current_temperature, 36.0)
        self.assertEqual(thermostat.native_target_temperature, 38.0)
        # Range limits come in °F from the spa: 80-104 °F
        self.assertEqual((thermostat.min_temp, thermostat.max_temp), (26.5, 40.0))

    async def test_set_temperature_in_half_degrees(self):
        await self.thermostat.async_set_temperature(temperature=38.5)
        await self.wait_until(lambda: self.fake.set_temp == 77)
        await self.wait_until(lambda: self.thermostat.native_target_temperature == 38.5)


if __name__ == "__main__":
    unittest.main(verbosity=2)
