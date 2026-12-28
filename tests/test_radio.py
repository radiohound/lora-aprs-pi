"""SX126x driver tests against a pretend chip (no hardware needed)."""

import unittest

from lora_aprs_pi import hardware
from lora_aprs_pi import sx126x as sx


class FakeGpio:
    def __init__(self):
        self.levels = {}

    def output(self, pin, level=0):
        if pin >= 0:
            self.levels[pin] = level

    def input(self, pin):
        if pin >= 0:
            self.levels.setdefault(pin, 0)

    def write(self, pin, level):
        if pin >= 0:
            self.levels[pin] = 1 if level else 0

    def read(self, pin):
        return self.levels.get(pin, 0)

    def close(self):
        pass


class FakeChip:
    """Answers SPI transfers the way an SX1262 would, closely enough for the driver."""

    def __init__(self, gpio, irq_pin, alive=True):
        self.gpio, self.irq_pin, self.alive = gpio, irq_pin, alive
        self.cad_detects = False
        self.cad_finishes = True
        self.log = []
        self.regs = {}
        self.buffer = bytearray(256)
        self.irq = 0
        self.rx = None            # (payload, rssi byte, snr byte, irq bits) to deliver

    def _raise(self, bits):
        self.irq |= bits
        self.gpio.levels[self.irq_pin] = 1

    def deliver(self, payload, rssi_b=200, snr_b=0xF6, extra_irq=0):
        self.buffer[0x10:0x10 + len(payload)] = payload
        self.rx = (len(payload), 0x10)
        self.pkt = [rssi_b, snr_b, rssi_b]
        self._raise(sx.IRQ_RX_DONE | extra_irq)

    def xfer(self, data):
        data = list(data)
        op = data[0]
        self.log.append(data)
        out = [0] * len(data)
        if not self.alive:
            return out
        if op == sx.WRITE_REGISTER:
            addr = (data[1] << 8) | data[2]
            for i, b in enumerate(data[3:]):
                self.regs[addr + i] = b
        elif op == sx.READ_REGISTER:
            addr = (data[1] << 8) | data[2]
            for i in range(len(data) - 4):
                out[4 + i] = self.regs.get(addr + i, 0)
        elif op == sx.GET_IRQ_STATUS:
            out[2], out[3] = self.irq >> 8, self.irq & 0xFF
        elif op == sx.CLEAR_IRQ_STATUS:
            self.irq = 0
            self.gpio.levels[self.irq_pin] = 0
        elif op == sx.GET_RX_BUFFER_STATUS:
            out[2], out[3] = self.rx
        elif op == sx.GET_PACKET_STATUS:
            out[2:5] = self.pkt
        elif op == sx.READ_BUFFER:
            start = data[1]
            out[3:] = list(self.buffer[start:start + len(data) - 3])
        elif op == sx.WRITE_BUFFER:
            self.buffer[data[1]:data[1] + len(data) - 2] = bytes(data[2:])
        elif op == sx.SET_CAD:
            if self.cad_finishes:
                self.irq |= sx.IRQ_CAD_DONE | (sx.IRQ_CAD_DETECTED if self.cad_detects else 0)
        elif op == sx.SET_TX:
            self._raise(sx.IRQ_TX_DONE)
        elif op == sx.GET_RSSI_INST:
            out[2] = 220                                 # -110 dBm
        return out

    def close(self):
        pass

    def sent(self, op):
        return [d for d in self.log if d[0] == op]


SETTINGS = {"freq_mhz": 433.775, "sf": 12, "bw_khz": 125, "cr": 5,
            "preamble": 8, "sync_word": 0x12, "chip_dbm": -5}


def make_radio(alive=True):
    prof = hardware.resolve({"profile": "meshadv_m33s"})
    gpio = FakeGpio()
    chip = FakeChip(gpio, prof["irq"], alive)
    radio = sx.SX126x(prof, spi=chip, gpio=gpio)
    return radio, chip, gpio, prof


class TestHelpers(unittest.TestCase):
    def test_airtime_matches_lora_formula(self):
        self.assertAlmostEqual(sx.airtime_s(58, 7, 125) * 1000, 112.9, places=1)
        self.assertAlmostEqual(sx.airtime_s(58, 9, 125) * 1000, 369.7, places=1)
        self.assertAlmostEqual(sx.airtime_s(58, 12, 125) * 1000, 2629.6, places=1)

    def test_sync_word_lora_aprs(self):
        self.assertEqual(sx.sync_word_bytes(0x12), [0x14, 0x24])

    def test_frequency_word(self):
        self.assertEqual(sx.freq_word(433_775_000), round(433_775_000 * 2 ** 25 / 32e6))

    def test_image_calibration_any_frequency(self):
        self.assertEqual(sx.image_cal_bytes(433.775), (0x6B, 0x6F))
        self.assertEqual(sx.image_cal_bytes(915.0), (0xE1, 0xE9))
        lo, hi = sx.image_cal_bytes(445.0)          # outside the datasheet's bands
        self.assertTrue(lo * 4 <= 445.0 <= hi * 4)

    def test_ldro_by_symbol_time(self):
        self.assertTrue(sx.needs_ldro(12, 125))
        self.assertTrue(sx.needs_ldro(11, 125))
        self.assertTrue(sx.needs_ldro(12, 250))       # 16.38 ms symbols
        self.assertTrue(sx.needs_ldro(10, 62.5))      # 16.38 ms symbols
        self.assertFalse(sx.needs_ldro(11, 250))
        self.assertFalse(sx.needs_ldro(9, 125))

    def test_bandwidth_codes(self):
        self.assertEqual(sx.bw_code(125), 0x04)
        self.assertEqual(sx.bw_code(62.5), 0x03)
        with self.assertRaises(sx.RadioError):
            sx.bw_code(100)


class TestChannelActivityDetection(unittest.TestCase):
    """Listen before talk: the chip's CAD, started and read the way the Semtech datasheet and RadioLib do it."""

    def setUp(self):
        self.radio, self.chip, self.gpio, self.prof = make_radio()
        self.radio.begin(SETTINGS)
        self.radio.start_rx()
        self.chip.log.clear()

    def test_free_channel(self):
        self.assertFalse(self.radio.channel_busy())

    def test_busy_channel(self):
        self.chip.cad_detects = True
        self.assertTrue(self.radio.channel_busy())

    def test_the_parameters_are_the_recommended_ones_for_the_spreading_factor(self):
        self.radio.channel_busy()
        (params,) = self.chip.sent(sx.SET_CAD_PARAMS)
        # 4 symbols, peak SF + 13, minimum 10, back to standby when done, no timeout
        self.assertEqual(params[1:], [0x02, 12 + 13, 10, 0x00, 0, 0, 0])
        self.assertEqual(len(self.chip.sent(sx.SET_CAD)), 1)
        s = dict(SETTINGS, sf=7)
        self.radio.configure(s)
        self.chip.log.clear()
        self.radio.channel_busy()
        self.assertEqual(self.chip.sent(sx.SET_CAD_PARAMS)[0][2], 7 + 13)

    def test_it_goes_back_to_receive(self):
        self.radio.channel_busy()
        ops = [d[0] for d in self.chip.log]
        self.assertEqual(ops[-1], sx.SET_RX)
        self.assertEqual(self.gpio.levels[self.prof["rx_en"]], 1)
        self.assertEqual(self.gpio.levels[self.prof["tx_en"]], 0)

    def test_a_packet_that_is_arriving_is_busy_without_starting_cad(self):
        self.chip.irq = sx.IRQ_PREAMBLE
        self.assertTrue(self.radio.channel_busy())
        self.assertEqual(self.chip.sent(sx.SET_CAD), [])

    def test_a_received_packet_not_yet_read_is_not_thrown_away(self):
        self.chip.deliver(b"<\xff\x01N0CALL>APLRT1:>x")
        self.assertTrue(self.radio.channel_busy())
        self.assertEqual(self.chip.sent(sx.SET_CAD), [])
        self.assertEqual(self.chip.sent(sx.CLEAR_IRQ_STATUS), [])        # nothing cleared, so poll() still gets it
        self.assertIsNotNone(self.radio.poll())

    def test_a_chip_that_never_finishes_is_an_error(self):
        self.chip.cad_finishes = False
        with self.assertRaises(sx.RadioError):
            self.radio.channel_busy()


class TestCadOnTheSendingChannel(unittest.TestCase):
    def test_parked_on_voice_it_checks_the_channel_it_sends_on_and_comes_back(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.park((434.1, 7))
        chip.log.clear()
        radio.channel_busy()
        ops = [d[0] for d in chip.log]
        self.assertEqual(ops.count(sx.SET_RF_FREQUENCY), 2)          # to 433.775 for the check, back to 434.1 to listen
        self.assertEqual(radio._tuned, (434.1, 7, 125.0))


class TestPower(unittest.TestCase):
    def test_33dbm_module_stays_inside_its_limit(self):
        p = hardware.PROFILES["meshadv_m33s"]
        self.assertEqual(hardware.chip_power(33, p), 22)
        self.assertEqual(hardware.chip_power(40, p), 22)
        self.assertEqual(hardware.chip_power(20, p), 7)         # measured: chip 7 is about 20 dBm on this module
        self.assertEqual(hardware.chip_power(0, p), -9)

    def test_33dbm_module_measured_curve(self):
        p = hardware.PROFILES["meshadv_m33s"]
        self.assertEqual([hardware.antenna_power(c, p) for c in (0, 2, 10, 16, 22)], [14.1, 15.9, 23.0, 27.2, 30.3])
        self.assertEqual(hardware.antenna_power(7, p), 20.2)        # between points
        self.assertEqual(hardware.antenna_power(8, p), 21.1)        # what the old chip limit of 8 gave
        self.assertEqual(hardware.chip_power(27, p), 16)             # measured: chip 16 is about 27.2 dBm
        self.assertEqual(hardware.chip_power(16, p), 2)
        self.assertEqual(max(hardware.antenna_by_chip(p)), 22)

    def test_30dbm_module(self):
        p = hardware.PROFILES["meshadv_m30s"]
        self.assertEqual(hardware.chip_power(30, p), 22)
        self.assertEqual([hardware.antenna_power(c, p) for c in (4, 10, 18, 22)], [17.6, 22.5, 27.7, 29.1])
        self.assertEqual(hardware.chip_power(20, p), 7)            # measured: chip 7 is about 20 dBm

    def test_custom_pins(self):
        p = hardware.resolve({"profile": "custom", "custom": {"cs": 7, "busy": 5, "max_chip_dbm": 14}})
        self.assertEqual((p["cs"], p["busy"], p["max_chip_dbm"]), (7, 5, 14))

    def test_custom_board_starts_low_and_is_capped(self):
        self.assertEqual(hardware.resolve({"profile": "custom"})["max_chip_dbm"], 8)
        self.assertEqual(hardware.resolve({"profile": "custom", "custom": {"max_chip_dbm": 40}})["max_chip_dbm"], 22)


class TestDriver(unittest.TestCase):
    def test_begin_configures_lora_aprs(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        self.assertIn([sx.CALIBRATE_IMAGE, 0x6B, 0x6F], chip.log)
        self.assertIn([sx.SET_MODULATION_PARAMS, 12, 0x04, 1, 1], chip.log)   # SF12 BW125 CR4/5 LDRO
        pp = chip.sent(sx.SET_PACKET_PARAMS)[-1]
        self.assertEqual(pp[3], 0x00)   # explicit header
        self.assertEqual(pp[5], 0x01)   # CRC on
        self.assertIn([sx.SET_TX_PARAMS, (-5) & 0xFF, 0x04], chip.log)
        self.assertEqual([chip.regs[0x0740], chip.regs[0x0741]], [0x14, 0x24])

    def test_dead_radio_is_reported(self):
        radio, _, _, _ = make_radio(alive=False)
        with self.assertLogs("sx126x", "WARNING"), self.assertRaises(sx.RadioError) as cm:
            radio.begin(SETTINGS)
        self.assertIn("No answer from the radio", str(cm.exception))

    def test_receive_reads_payload_and_signal(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()
        self.assertIsNone(radio.poll())
        chip.deliver(b"<\xff\x01N0CALL>APZ:>hi", rssi_b=200, snr_b=0xF6)
        payload, rssi, snr, fo = radio.poll()
        self.assertEqual(payload, b"<\xff\x01N0CALL>APZ:>hi")
        self.assertEqual((rssi, snr, fo), (-100.0, -2.5, 0))

    def test_crc_error_gives_no_payload(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()
        chip.deliver(b"garbled", extra_irq=sx.IRQ_CRC_ERR)
        payload, rssi, snr, fo = radio.poll()
        self.assertIsNone(payload)
        self.assertEqual(radio.damaged, b"garbled")           # set aside for voice to repair
        chip.deliver(b"whole")
        self.assertEqual((radio.poll()[0], radio.damaged), (b"whole", None))
        chip.deliver(b"garbled", extra_irq=sx.IRQ_HEADER_ERR)
        self.assertEqual((radio.poll()[0], radio.damaged), (None, None))

    def test_transmit_then_back_to_receive(self):
        radio, chip, gpio, prof = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()
        frame = b"<\xff\x01N0CALL>APZ:>test"
        radio.transmit(frame)
        self.assertIn([sx.WRITE_BUFFER, 0x00, *frame], chip.log)
        self.assertEqual(chip.sent(sx.SET_PACKET_PARAMS)[-2][4], len(frame))
        self.assertEqual(chip.log[-1][0], sx.SET_RX)       # listening again
        self.assertEqual(gpio.levels[prof["rx_en"]], 1)
        self.assertEqual(gpio.levels[prof["tx_en"]], 0)

    def test_voice_channel(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()

        def tuned():
            f = chip.sent(sx.SET_RF_FREQUENCY)[-1]
            word = int.from_bytes(bytes(f[1:5]), "big")
            return round(word * 32e6 / 2 ** 25 / 1e6, 3), chip.sent(sx.SET_MODULATION_PARAMS)[-1][1]
        radio.park((433.2, 7))
        self.assertEqual(tuned(), (433.2, 7))
        radio.transmit(b"voice", sf=7, freq_mhz=433.2)
        self.assertEqual(tuned(), (433.2, 7))             # still listening there
        radio.transmit(b"aprs")                           # an APRS packet goes on the APRS channel
        self.assertEqual(chip.sent(sx.SET_TX)[-1][0], sx.SET_TX)
        self.assertIn((433.775, 12), [(round(int.from_bytes(bytes(f[1:5]), "big") * 32e6 / 2 ** 25 / 1e6, 3), 12)
                                      for f in chip.sent(sx.SET_RF_FREQUENCY)[-3:]])
        self.assertEqual(tuned(), (433.2, 7))             # and back to listening for voice
        radio.park(None)
        self.assertEqual(tuned(), (433.775, 12))

    def test_the_full_power_pa_settings_on_both_bands(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        self.assertEqual(chip.sent(sx.SET_PA_CONFIG)[-1], [sx.SET_PA_CONFIG, 0x04, 0x07, 0x00, 0x01])
        radio.configure(dict(SETTINGS, freq_mhz=915.0))
        self.assertEqual(chip.sent(sx.SET_PA_CONFIG)[-1], [sx.SET_PA_CONFIG, 0x04, 0x07, 0x00, 0x01])

    def test_dio2_left_alone_when_pi_drives_the_switch(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        self.assertIn([sx.SET_DIO2_AS_RF_SWITCH, 0x00], chip.log)

    def test_only_read_interrupts_are_cleared(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()
        chip.deliver(b"<\xff\x01N0CALL>APZ:>hi")
        radio.poll()
        self.assertEqual(chip.sent(sx.CLEAR_IRQ_STATUS)[-1], [sx.CLEAR_IRQ_STATUS, 0x00, sx.IRQ_RX_DONE])

    def test_failed_setup_gives_back_pins(self):
        prof = dict(hardware.resolve({"profile": "meshadv_m33s"}))

        class BrokenGpio(FakeGpio):
            closed = False

            def input(self, pin):
                raise sx.RadioError("GPIO 16 is in use by another program")

            def close(self):
                BrokenGpio.closed = True

        gpio = BrokenGpio()
        with self.assertRaises(sx.RadioError):
            sx.SX126x(prof, spi=FakeChip(gpio, prof["irq"]), gpio=gpio)
        self.assertTrue(BrokenGpio.closed)

    def test_frequency_error_as_radiolib(self):
        radio, chip, _, _ = make_radio()
        radio.begin(SETTINGS)
        radio.start_rx()
        # -1000 in 20-bit two's complement at 125 kHz: 1000 * 125000 * 155 / 160e6 = 121 Hz low
        raw = (1 << 20) - 1000
        chip.regs.update({0x076B: raw >> 16, 0x076C: (raw >> 8) & 0xFF, 0x076D: raw & 0xFF})
        chip.deliver(b"<\xff\x01N0CALL>APZ:>hi")
        self.assertEqual(radio.poll()[3], -121)

    def test_oversize_packet_refused(self):
        radio, _, _, _ = make_radio()
        radio.begin(SETTINGS)
        with self.assertRaises(sx.RadioError):
            radio.transmit(bytes(256))


if __name__ == "__main__":
    unittest.main()


class TestNoiseReading(unittest.TestCase):
    """The noise floor must not be the stations' own packets."""

    def setUp(self):
        self.radio, self.chip, self.gpio, _ = make_radio()
        self.radio.begin(SETTINGS)
        self.radio.start_rx()

    def test_arriving_flags_are_read_but_do_not_wake_dio1(self):
        p = self.chip.sent(sx.SET_DIO_IRQ_PARAMS)[-1]
        flagged, dio1 = (p[1] << 8) | p[2], (p[3] << 8) | p[4]
        self.assertTrue(flagged & sx.IRQ_ARRIVING)
        self.assertFalse(dio1 & sx.IRQ_ARRIVING)

    def test_quiet_channel_is_measured(self):
        self.assertEqual(self.radio.rssi_now(), -110.0)

    def test_no_reading_while_a_packet_arrives(self):
        self.chip.irq = sx.IRQ_PREAMBLE | sx.IRQ_HEADER_VALID
        self.assertIsNone(self.radio.rssi_now())
        self.chip.irq = 0                                 # the packet was read and the flags cleared
        self.assertEqual(self.radio.rssi_now(), -110.0)

    def test_false_preamble_is_given_up_on(self):
        from unittest import mock
        self.chip.irq = sx.IRQ_PREAMBLE
        with mock.patch("time.monotonic", return_value=1000.0):
            self.assertIsNone(self.radio.rssi_now())
        with mock.patch("time.monotonic", return_value=1010.0):   # longer than a 120-byte SF12 packet
            self.assertEqual(self.radio.rssi_now(), -110.0)
        self.assertEqual(self.chip.irq, 0)

    def test_no_reading_value_is_ignored(self):
        orig = self.chip.xfer
        def xfer(data):
            out = orig(data)
            if data[0] == sx.GET_RSSI_INST:
                out[2] = 255
            return out
        self.chip.xfer = xfer
        self.assertIsNone(self.radio.rssi_now())
