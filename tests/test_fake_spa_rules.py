"""The emulator's pump rules, as on a real Balboa BP spa (TP600/TP400 and TP800/TP900 user guides)."""

import unittest

import fake_spa

PUMP_1, PUMP_2, PUMP_3 = 0x04, 0x05, 0x06
SOAK = 0x1D
HOLD = 0x3C


class SpaRules(unittest.TestCase):
    pump_speeds = 2

    def setUp(self):
        self.spa = fake_spa.FakeSpa(pump_speeds=self.pump_speeds)
        self.spa.clock = lambda: 600  # 10:00, outside both filter cycles
        self.spa.set_temp = self.spa.current_temp  # no heating
        self.spa.next_poll = 10**9  # no temperature polling unless a test asks for it
        self.spa.update()

    def press(self, item, times=1):
        """Press a button on the panel."""
        for _ in range(times):
            self.spa.handle_command(fake_spa.TOGGLE_ITEM, bytes([item, 0]))

    def wait(self, seconds):
        for _ in range(int(seconds)):
            self.spa.tick()

    def circulation_bit(self):
        return bool(self.spa.status_payload()[13] & 0x02)


class TwoSpeedPumpRules(SpaRules):
    def test_idle_spa_cycles_pump_1_normally(self):
        self.assertEqual(self.spa.pumps[0], 0)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 1)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 2)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_heating_runs_pump_1_low_which_cannot_be_turned_off(self):
        self.spa.set_temp = self.spa.current_temp + 4
        self.wait(1)
        self.assertEqual(self.spa.pumps[0], 1)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 2)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 1, "the button only switches High on and off")

    def test_filter_cycle_runs_pump_1_low(self):
        self.spa.clock = lambda: 20 * 60 + 30  # 20:30, in filter cycle 1
        self.wait(1)
        self.assertEqual(self.spa.pumps[0], 1)
        self.spa.clock = lambda: 600
        self.wait(self.spa.PUMP_1_RUN_ON + 1)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_other_pump_starts_pump_1_low_which_stops_a_moment_after(self):
        self.press(PUMP_2)
        self.assertEqual(self.spa.pumps[:2], [1, 1])
        self.press(PUMP_2, times=2)  # Low -> High -> Off
        self.assertEqual(self.spa.pumps[1], 0)
        self.assertEqual(self.spa.pumps[0], 1, "pump 1 keeps running a few moments")
        self.wait(self.spa.PUMP_1_RUN_ON + 1)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_timeouts_follow_the_user_guides(self):
        self.assertEqual((self.spa.LOW_TIMEOUT, self.spa.HIGH_TIMEOUT), (30 * 60, 15 * 60))

    def test_pump_1_high_started_by_hand_stops_after_15_minutes(self):
        self.press(PUMP_2)
        self.press(PUMP_1)  # automatic Low -> High
        self.assertEqual(self.spa.pumps[0], 2)
        self.press(PUMP_2, times=2)
        self.wait(self.spa.PUMP_1_RUN_ON + 1)
        self.assertEqual(self.spa.pumps[0], 2)
        self.wait(self.spa.HIGH_TIMEOUT)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_pump_1_high_returns_to_low_during_a_filter_cycle(self):
        self.spa.clock = lambda: 20 * 60 + 30  # 20:30, in filter cycle 1
        self.wait(1)
        self.press(PUMP_1)  # automatic Low -> High
        self.wait(self.spa.HIGH_TIMEOUT + 1)
        self.assertEqual(self.spa.pumps[0], 1, "the filter cycle still needs pump 1 Low")

    def test_pump_1_low_started_by_hand_stops_after_30_minutes(self):
        self.press(PUMP_1)
        self.wait(self.spa.LOW_TIMEOUT - 5)
        self.assertEqual(self.spa.pumps[0], 1)
        self.wait(10)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_low_speed_stops_after_30_minutes(self):
        self.press(PUMP_2)
        self.wait(self.spa.LOW_TIMEOUT - 5)
        self.assertEqual(self.spa.pumps[1], 1)
        self.wait(10)
        self.assertEqual(self.spa.pumps[1], 0)
        self.wait(self.spa.PUMP_1_RUN_ON + 1)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_high_speed_stops_after_15_minutes(self):
        self.press(PUMP_2, times=2)
        self.wait(self.spa.HIGH_TIMEOUT - 5)
        self.assertEqual(self.spa.pumps[1], 2)
        self.wait(10)
        self.assertEqual(self.spa.pumps[1], 0)

    def test_each_pump_times_out_at_its_own_speed(self):
        self.press(PUMP_2)  # Low: 30 minutes
        self.press(PUMP_3, times=2)  # High: 15 minutes
        self.wait(self.spa.HIGH_TIMEOUT + 5)
        self.assertEqual(self.spa.pumps[1:3], [1, 0])
        self.wait(self.spa.LOW_TIMEOUT - self.spa.HIGH_TIMEOUT)
        self.assertEqual(self.spa.pumps[1:3], [0, 0])

    def test_touching_a_pump_restarts_the_time_out(self):
        self.press(PUMP_2)
        self.wait(20 * 60)
        self.press(PUMP_3)
        self.wait(20 * 60)
        self.assertEqual(self.spa.pumps[1:3], [1, 1], "20 + 20 minutes: still running")
        self.wait(10 * 60 + 5)
        self.assertEqual(self.spa.pumps[1:3], [0, 0])

    def test_raising_the_speed_restarts_the_time_out(self):
        self.press(PUMP_2)
        self.wait(20 * 60)
        self.press(PUMP_2)  # Low -> High: 15 more minutes
        self.wait(self.spa.HIGH_TIMEOUT - 5)
        self.assertEqual(self.spa.pumps[1], 2)
        self.wait(10)
        self.assertEqual(self.spa.pumps[1], 0)

    def test_ready_mode_polls_with_pump_1_low(self):
        self.spa.next_poll = self.spa.now + 5
        self.wait(6)
        self.assertEqual(self.spa.pumps[0], 1)
        self.wait(self.spa.POLL_DURATION + self.spa.PUMP_1_RUN_ON)
        self.assertEqual(self.spa.pumps[0], 0)
        self.assertEqual(self.spa.next_poll - self.spa.poll_until, self.spa.POLL_INTERVAL - self.spa.POLL_DURATION)

    def test_rest_mode_does_not_poll(self):
        self.spa.heat_mode = 1
        self.spa.next_poll = self.spa.now + 5
        self.wait(10)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_rest_mode_only_heats_during_filter_cycles(self):
        self.spa.heat_mode = 1
        self.spa.set_temp = self.spa.current_temp + 4
        self.assertFalse(self.spa.is_heating())
        self.spa.clock = lambda: 20 * 60 + 30
        self.assertTrue(self.spa.is_heating())

    def test_pump_1_in_rest_enters_ready_in_rest_until_set_temperature(self):
        self.spa.heat_mode = 1
        self.spa.set_temp = self.spa.current_temp + 1
        self.press(PUMP_1)
        self.assertEqual(self.spa.heat_mode, 2)
        self.assertTrue(self.spa.is_heating())
        self.wait(10)  # one degree
        self.assertEqual(self.spa.heat_mode, 1)

    def test_ready_in_rest_ends_after_one_hour(self):
        self.spa.heat_mode = 1
        self.spa.set_temp = 104
        self.spa.time_scale = 600  # 10 minutes per tick: the water barely warms up
        self.press(PUMP_1)
        self.wait(5)
        self.assertEqual(self.spa.heat_mode, 2)
        self.wait(2)
        self.assertEqual(self.spa.heat_mode, 1)

    def test_hold_stops_every_pump_for_one_hour(self):
        self.press(PUMP_2)
        self.press(HOLD)
        self.assertEqual(self.spa.pumps, [0] * 6)
        self.press(PUMP_3)
        self.assertEqual(self.spa.pumps, [0] * 6, "Hold mode disables the pumps")
        self.assertEqual(self.spa.status_payload()[7], 60)
        self.wait(self.spa.HOLD_TIMEOUT)
        self.assertFalse(self.spa.hold_mode)
        self.assertEqual(self.spa.status_payload()[0], 0x00)

    def test_soak_stops_every_pump(self):
        self.press(PUMP_2)
        self.press(PUMP_1)  # automatic Low -> High
        self.press(SOAK)
        self.assertEqual(self.spa.pumps, [0] * 6)
        self.wait(self.spa.HIGH_TIMEOUT)
        self.assertEqual(self.spa.pumps, [0] * 6)

    def test_soak_keeps_the_heater_pump_when_heating(self):
        self.spa.set_temp = self.spa.current_temp + 4
        self.press(PUMP_2)
        self.press(SOAK)
        self.assertEqual(self.spa.pumps, [1, 0, 0, 0, 0, 0])

    def test_time_scale_speeds_up_the_timers(self):
        self.spa.time_scale = 60
        self.press(PUMP_2)
        self.wait(self.spa.LOW_TIMEOUT / 60 + 1)
        self.assertEqual(self.spa.pumps[1], 0)


class SingleSpeedPumpRules(SpaRules):
    pump_speeds = 1

    def test_pump_1_is_not_the_heater_pump(self):
        self.spa.set_temp = self.spa.current_temp + 4
        self.wait(1)
        self.assertEqual(self.spa.pumps[0], 0)
        self.assertTrue(self.circulation_bit(), "the circulation pump heats instead")
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 2)
        self.press(PUMP_1)
        self.assertEqual(self.spa.pumps[0], 0)

    def test_circulation_pump_follows_the_other_pumps(self):
        self.assertFalse(self.circulation_bit())
        self.press(PUMP_2)
        self.assertTrue(self.circulation_bit())

    def test_pumps_started_by_hand_stop_after_15_minutes(self):
        # A single-speed pump is reported as High
        self.press(PUMP_2)
        self.wait(self.spa.HIGH_TIMEOUT - 5)
        self.assertEqual(self.spa.pumps[1], 2)
        self.wait(10)
        self.assertEqual(self.spa.pumps[1], 0)


if __name__ == "__main__":
    unittest.main()
