"""Balboa bwa Wi-Fi module emulator for developing Spa Client without a spa.

It listens on TCP port 4257 like the real module, sends a status update every
second and answers the requests Spa Client sends during setup. Every piece of
equipment is present (6 pumps, 2 lights, circulation pump, blower, mister,
2 auxiliaries), so all entities are created.

Commands change the emulated state, and the water slowly heats up to the set
temperature. A spa has either two-speed pumps (each toggle: Off -> Low -> High
-> Off) or single-speed pumps (Off <-> High), never a mix of both.

The pumps follow the Balboa BP rules (TP600/TP400 and TP800/TP900 user guides):

- With two-speed pumps, pump 1 Low is the heater pump. It runs on its own while
  the spa heats, during filter cycles, while polling the water temperature in
  Ready mode (1 minute every 30 minutes), in Ready in Rest, and while any other
  pump or the blower runs. It then cannot be turned off from the panel: its
  button only switches High on and off. It stops a few moments after the last
  reason to run, unless it was started by hand.
- With single-speed pumps, the circulation pump does that job instead.
- Pumps started by hand stop after 30 minutes at Low and 15 minutes at High.
  Touching a pump again restarts these time-outs.
- In Rest, starting pump 1 enters Ready in Rest: the spa heats until the set
  temperature is reached or for 1 hour, then goes back to Rest. In Rest, the spa
  only heats during filter cycles.
- Hold mode stops every pump for 1 hour.

Usage (Python 3.8+, standard library only):

    python tests/fake_spa.py [--host 0.0.0.0] [--port 4257] [--celsius] [--single-speed] [--time-scale 60]

--time-scale speeds up the spa's timers (pump timeouts, polling, Hold, Ready in
Rest): with 60, the 20-minute pump timeout lasts 20 seconds.

Then add the Spa Client integration in Home Assistant with the IP address of
the computer running the emulator. The unit tests also use this module.
"""
import argparse
import asyncio
from datetime import datetime
import logging

_LOGGER = logging.getLogger("fake_spa")

PORT = 4257

# Messages sent by the module
STATUS_UPDATE = b"\xff\xaf\x13"
FILTER_CYCLES = b"\x0a\xbf\x23"
INFORMATION = b"\x0a\xbf\x24"
ADDITIONAL_INFORMATION = b"\x0a\xbf\x25"
PREFERENCES = b"\x0a\xbf\x26"
FAULT_LOG = b"\x0a\xbf\x28"
GFCI_TEST = b"\x0a\xbf\x2b"
CONFIGURATION = b"\x0a\xbf\x2e"
MODULE_IDENTIFICATION = b"\x0a\xbf\x94"

# Messages sent by Spa Client
SETTINGS_REQUEST = b"\x0a\xbf\x22"
MODULE_IDENTIFICATION_REQUEST = b"\x0a\xbf\x04"
TOGGLE_ITEM = b"\x0a\xbf\x11"
SET_TEMPERATURE = b"\x0a\xbf\x20"
SET_TIME = b"\x0a\xbf\x21"
SET_FILTER_CYCLES = FILTER_CYCLES

# A made-up address in Balboa's OUI (00:15:27)
MAC_ADDRESS = bytes([0x00, 0x15, 0x27, 0xAA, 0xBB, 0xCC])
MODEL = b"BP2100G1"


def compute_checksum(content):
    """CRC-8 of the length byte, message type and payload (Balboa variant)."""
    crc = 0xB5
    for value in content:
        for bit in range(7, -1, -1):
            high = crc & 0x80
            crc = ((crc << 1) & 0xFF) | ((value >> bit) & 1)
            if high:
                crc ^= 0x07
    for _ in range(8):
        crc = ((crc << 1) ^ (0x07 if crc & 0x80 else 0)) & 0xFF
    return crc ^ 0x02


def frame(message_type, payload):
    """Encode one message: 7E, length, type, payload, checksum, 7E."""
    content = bytes([5 + len(payload)]) + message_type + bytes(payload)
    return b"\x7e" + content + bytes([compute_checksum(content)]) + b"\x7e"


class FakeSpa:
    """State of the emulated spa and the module's protocol."""

    # Timers of the spa, in seconds of spa time (see time_scale)
    # Pumps started by hand time out (TP600/TP800 user guides): Low after 30 minutes,
    # High after 15. A single-speed pump is reported as High.
    LOW_TIMEOUT = 30 * 60
    HIGH_TIMEOUT = 15 * 60
    PUMP_1_RUN_ON = 10  # pump 1 Low keeps running a few moments after the last reason to run
    POLL_INTERVAL = 30 * 60  # Ready mode checks the water temperature...
    POLL_DURATION = 60  # ...by running the heater pump this long
    READY_IN_REST_TIMEOUT = 60 * 60
    HOLD_TIMEOUT = 60 * 60

    def __init__(self, celsius=False, pump_speeds=2, time_scale=1):
        self.celsius = celsius
        self.pump_speeds = pump_speeds  # 1 or 2, the same for every pump
        self.time_scale = time_scale  # spa seconds per real second
        # Temperatures are in °F, or in half degrees Celsius
        self.current_temp = 72 if celsius else 96
        self.set_temp = 76 if celsius else 100
        self.clock_offset = 0  # minutes added to the computer's clock
        self.clock_24h = True
        self.heat_mode = 0  # 0 = Ready, 1 = Rest, 2 = Ready in Rest
        self.heat_waiting = False  # Heating requested but not started yet
        self.temp_range = 1  # 0 = Low, 1 = High
        self.hold_mode = False
        self.pumps = [0] * 6  # 0 = Off, 1 = Low, 2 = High
        self.lights = [False, False]
        self.blower = False
        self.mister = False
        self.aux = [False, False]
        self.filter_cycles = [20, 0, 2, 0, 0x80 | 8, 0, 1, 0]  # 20:00 2h; 08:00 1h, enabled
        self.fault_log = (3, 16)  # number of entries, message code of the last one (16: water flow is low)
        self.writers = set()
        self._ticks = 0
        # Spa time, in seconds, and the deadlines of its timers
        self.now = 0
        self.manual_until = [None] * 6  # when each pump started by hand times out
        self.run_on_until = None
        self.next_poll = self.POLL_INTERVAL
        self.poll_until = None
        self.ready_in_rest_until = None
        self.hold_until = None
        self.pump_1_manual = False  # pump 1 runs because someone started it
        self._pump_1_seen = 0

    # Messages sent by the module

    def clock(self):
        """Minutes since midnight on the spa's clock."""
        now = datetime.now()
        return (now.hour * 60 + now.minute + self.clock_offset) % 1440

    def filter_mode(self, minutes):
        """0 = none, 1 = cycle 1, 2 = cycle 2, 3 = both."""
        fc = self.filter_cycles
        mode = 0
        for bit, (start, duration, enabled) in enumerate((
            (fc[0] * 60 + fc[1], fc[2] * 60 + fc[3], True),
            ((fc[4] & 0x7F) * 60 + fc[5], fc[6] * 60 + fc[7], bool(fc[4] & 0x80)),
        )):
            if enabled and (minutes - start) % 1440 < duration:
                mode |= 1 << bit
        return mode

    def status_payload(self):
        minutes = self.clock()
        filter_mode = self.filter_mode(minutes)
        payload = bytearray(27)
        payload[0] = 0x05 if self.hold_mode else 0x00
        payload[2] = self.current_temp
        payload[3], payload[4] = divmod(minutes, 60)
        payload[5] = self.heat_mode
        payload[7] = self.hold_remaining()
        payload[9] = int(self.celsius) | int(self.clock_24h) << 1 | filter_mode << 2
        heating = 1 if self.is_heating() else 2 if self.heat_waiting else 0
        payload[10] = heating << 4 | self.temp_range << 2
        payload[11] = self.pumps[0] | self.pumps[1] << 2 | self.pumps[2] << 4 | self.pumps[3] << 6
        payload[12] = self.pumps[4] | self.pumps[5] << 2
        if self.pump_speeds == 2:
            circulation = self.pumps[0] != 0 or filter_mode != 0
        else:
            circulation = self.circulation_needed()
        payload[13] = int(circulation) << 1 | (0x03 if self.blower else 0) << 2
        payload[14] = (0x03 if self.lights[0] else 0) | (0x0C if self.lights[1] else 0)
        payload[15] = int(self.mister) | int(self.aux[0]) << 3 | int(self.aux[1]) << 4
        payload[20] = self.set_temp
        return payload

    def response(self, message_type, payload):
        """Return the reply to a request, or None."""
        if message_type == MODULE_IDENTIFICATION_REQUEST:
            body = bytearray(25)
            body[3:9] = MAC_ADDRESS
            body[17:20] = MAC_ADDRESS[:3]
            body[20:22] = b"\xff\xff"
            body[22:25] = MAC_ADDRESS[3:]
            return frame(MODULE_IDENTIFICATION, body)
        if message_type != SETTINGS_REQUEST or not payload:
            return None
        if payload[0] == 0x00:
            # Pumps 1-4 (2 bits each), pumps 5-6, lights, circulation pump + blower, mister + aux
            if self.pump_speeds == 1:
                pumps = [0x55, 0x41]
            else:
                pumps = [0xAA, 0x82]
            return frame(CONFIGURATION, pumps + [0xC3, 0x81, 0x33, 0x00])
        if payload[0] == 0x01:
            return frame(FILTER_CYCLES, self.filter_cycles)
        if payload[0] == 0x02:
            body = [100, 201, 47, 0] + list(MODEL) + [1, 0x12, 0x34, 0x56, 0x78, 0x01, 0x0A, 0x00, 0x00]
            return frame(INFORMATION, body)
        if payload[0] == 0x04:
            return frame(ADDITIONAL_INFORMATION, [0, 0, 80, 99, 80, 104, 0, 0x3F, 0])
        if payload[0] == 0x08:
            body = bytearray(18)
            body[1], body[3], body[4] = 1, int(self.celsius), int(self.clock_24h)
            return frame(PREFERENCES, body)
        if payload[0] == 0x20:
            set_temp = 76 if self.celsius else 100
            entries, code = self.fault_log
            return frame(FAULT_LOG, [entries, max(entries - 1, 0), code, 2, 10, 30, 0, set_temp, set_temp, set_temp])
        if payload[0] == 0x80:
            return frame(GFCI_TEST, [1])
        return None

    # Commands sent by Spa Client

    def handle_command(self, message_type, payload):
        if message_type == TOGGLE_ITEM and payload:
            self.toggle(payload[0])
            self.update()
        elif message_type == SET_TEMPERATURE and payload:
            self.set_temp = payload[0]
        elif message_type == SET_TIME and len(payload) >= 2:
            self.clock_24h = bool(payload[0] & 0x80)
            wanted = (payload[0] & 0x7F) * 60 + payload[1]
            now = datetime.now()
            self.clock_offset = wanted - (now.hour * 60 + now.minute)
        elif message_type == SET_FILTER_CYCLES and len(payload) >= 8:
            self.filter_cycles = list(payload[:8])

    def toggle(self, item):
        if 0x04 <= item <= 0x09:
            self.toggle_pump(item - 0x04)
        elif item in (0x11, 0x12):
            self.lights[item - 0x11] = not self.lights[item - 0x11]
        elif item == 0x0C:
            self.blower = not self.blower
        elif item == 0x0E:
            self.mister = not self.mister
        elif item in (0x16, 0x17):
            self.aux[item - 0x16] = not self.aux[item - 0x16]
        elif item == 0x50:
            self.temp_range ^= 1
        elif item == 0x51:
            # Ready -> Rest, Rest -> Ready, Ready in Rest -> Rest
            self.heat_mode = 1 if self.heat_mode in (0, 2) else 0
        elif item == 0x3C:
            self.hold_mode = not self.hold_mode
            self.hold_until = self.now + self.HOLD_TIMEOUT if self.hold_mode else None
        elif item == 0x1D:
            # Soak: every pump stops (the rules restart pump 1 Low if the heater needs it)
            self.pumps = [0] * 6
            self.pump_1_manual, self.manual_until, self._pump_1_seen = False, [None] * 6, 0
        else:
            _LOGGER.info("Ignoring unknown toggle item 0x%02x", item)

    def toggle_pump(self, pump):
        if self.hold_mode:
            return  # Hold mode disables the pumps
        if self.pump_speeds == 1:
            self.pumps[pump] = 0 if self.pumps[pump] else 2
        elif pump == 0 and self.circulation_needed():
            # Pump 1 Low runs on its own: the button only switches High on and off
            self.pumps[0] = 1 if self.pumps[0] == 2 else 2
            self.pump_1_manual = self.pumps[0] == 2
        else:
            self.pumps[pump] = (self.pumps[pump] + 1) % 3
            if pump == 0:
                self.pump_1_manual = self.pumps[0] != 0
        if pump == 0:
            self._pump_1_seen = self.pumps[0]
            if self.heat_mode == 1 and self.pumps[0]:
                self.heat_mode = 2  # Ready in Rest: someone is using the spa
                self.ready_in_rest_until = self.now + self.READY_IN_REST_TIMEOUT
        # Touching a pump restarts the time-out of every pump started by hand
        self.manual_until = [None] * 6

    # Simulation

    def hold_remaining(self):
        """Minutes left in Hold mode."""
        if not self.hold_mode or self.hold_until is None:
            return 0
        return int(max(-(-(self.hold_until - self.now) // 60), 0))  # --time-scale may be a float

    def filter_running(self):
        return self.filter_mode(self.clock()) != 0

    def polling(self):
        return self.poll_until is not None and self.now < self.poll_until

    def is_heating(self):
        if self.hold_mode or self.current_temp >= self.set_temp:
            return False
        # Rest only heats during filter cycles
        return self.heat_mode in (0, 2) or self.filter_running()

    def circulation_needed(self):
        """True while the heater pump (pump 1 Low, or the circulation pump) must run."""
        if self.hold_mode:
            return False
        return (
            self.is_heating()
            or self.filter_running()
            or self.polling()
            or self.heat_mode == 2
            or any(self.pumps[1:])
            or self.blower
        )

    def update(self):
        """Apply the spa's automatic rules at the current spa time."""
        if self.hold_mode and self.hold_until is not None and self.now >= self.hold_until:
            self.hold_mode, self.hold_until = False, None
        if self.hold_mode:
            self.pumps = [0] * 6
            self.pump_1_manual, self.manual_until, self.run_on_until = False, [None] * 6, None
            self._pump_1_seen = 0
            return

        if self.pumps[0] != self._pump_1_seen:
            # Changed from outside the rules, as if pressed at the panel
            self.pump_1_manual = self.pumps[0] != 0

        if self.heat_mode == 2:
            if self.ready_in_rest_until is None:
                self.ready_in_rest_until = self.now + self.READY_IN_REST_TIMEOUT
            if self.now >= self.ready_in_rest_until or self.current_temp >= self.set_temp:
                self.heat_mode, self.ready_in_rest_until = 1, None
        else:
            self.ready_in_rest_until = None

        if self.heat_mode == 0 and self.now >= self.next_poll:
            self.poll_until = self.now + self.POLL_DURATION
            self.next_poll = self.now + self.POLL_INTERVAL

        for pump, speed in enumerate(self.pumps):
            manual = speed and (pump > 0 or self.pump_1_manual or self.pump_speeds == 1)
            if not manual:
                self.manual_until[pump] = None
            elif self.manual_until[pump] is None:
                self.manual_until[pump] = self.now + (self.LOW_TIMEOUT if speed == 1 else self.HIGH_TIMEOUT)
            elif self.now >= self.manual_until[pump]:
                self.manual_until[pump] = None
                if pump == 0:
                    self.pump_1_manual = False
                    # Pump 1 Low keeps running if the heater or another pump needs it
                    self.pumps[0] = 1 if self.pump_speeds == 2 and self.circulation_needed() else 0
                else:
                    self.pumps[pump] = 0

        if self.pump_speeds == 2:
            if self.circulation_needed():
                self.run_on_until = None
                if self.pumps[0] == 0:
                    self.pumps[0] = 1
            elif self.pumps[0] and not self.pump_1_manual:
                if self.run_on_until is None:
                    self.run_on_until = self.now + self.PUMP_1_RUN_ON
                elif self.now >= self.run_on_until:
                    self.pumps[0], self.run_on_until = 0, None
            else:
                self.run_on_until = None
        self._pump_1_seen = self.pumps[0]

    def tick(self, seconds=1):
        """Advance the simulation by one second of real time."""
        self._ticks += 1
        self.now += seconds * self.time_scale
        if self.is_heating() and self._ticks % 10 == 0:
            self.current_temp += 1
        elif self.current_temp > self.set_temp and self._ticks % 30 == 0:
            self.current_temp -= 1
        self.update()

    # Network

    async def handle_client(self, reader, writer):
        """Read the client's frames and answer them."""
        self.writers.add(writer)
        _LOGGER.info("Client connected: %s", writer.get_extra_info("peername"))
        try:
            writer.write(frame(STATUS_UPDATE, self.status_payload()))
            while True:
                while await reader.readexactly(1) != b"\x7e":
                    pass
                length = (await reader.readexactly(1))[0]
                if length < 5:
                    continue
                chunk = await reader.readexactly(length)
                if chunk[-1] != 0x7E or chunk[-2] != compute_checksum(bytes([length]) + chunk[:-2]):
                    _LOGGER.info("Ignoring invalid frame")
                    continue
                message_type, payload = chunk[:3], chunk[3:-2]
                _LOGGER.debug("Received %s %s", message_type.hex(" "), payload.hex(" "))
                reply = self.response(message_type, payload)
                if reply is None:
                    self.handle_command(message_type, payload)
                    reply = frame(STATUS_UPDATE, self.status_payload())
                writer.write(reply)
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            self.writers.discard(writer)
            writer.close()
            _LOGGER.info("Client disconnected")

    async def broadcast_status(self):
        """Send a status update every second, like the real module."""
        while True:
            await asyncio.sleep(1)
            self.tick()
            message = frame(STATUS_UPDATE, self.status_payload())
            for writer in list(self.writers):
                writer.write(message)

    async def serve(self, host="0.0.0.0", port=PORT):
        """Start the server and return it; the caller closes it."""
        server = await asyncio.start_server(self.handle_client, host, port)
        self._broadcast = asyncio.ensure_future(self.broadcast_status())
        return server

    async def close(self, server):
        self._broadcast.cancel()
        for writer in list(self.writers):
            writer.close()
        server.close()
        await server.wait_closed()


async def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--host", default="0.0.0.0", help="address to listen on (default: all)")
    parser.add_argument("--port", type=int, default=PORT, help="TCP port (default: 4257)")
    parser.add_argument("--celsius", action="store_true", help="use Celsius instead of Fahrenheit")
    parser.add_argument("--single-speed", action="store_true", help="single-speed pumps instead of two-speed")
    parser.add_argument(
        "--time-scale", type=float, default=1, help="speed up the spa's timers, e.g. 60: 15 minutes last 15 seconds"
    )
    parser.add_argument("--verbose", action="store_true", help="log every frame received")
    args = parser.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO, format="%(asctime)s %(message)s")

    spa = FakeSpa(celsius=args.celsius, pump_speeds=1 if args.single_speed else 2, time_scale=args.time_scale)
    server = await spa.serve(args.host, args.port)
    _LOGGER.info("Fake spa listening on %s:%s (Ctrl+C to stop)", args.host, args.port)
    try:
        await asyncio.Future()
    finally:
        await spa.close(server)


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        pass
