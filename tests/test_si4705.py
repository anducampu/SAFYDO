"""Si4705 command encoding and order rules, with a fake bus (no hardware).

Run from the repo root: python3 -m unittest tests.test_si4705
"""

from __future__ import annotations

import unittest

from backend.services import si4705 as si
from backend.services.tuners import Si4705Tuner


class FakeBus:
    """Records writes; answers reads with CTS plus canned replies per command."""

    def __init__(self, replies: dict[int, bytes] | None = None, stc_after: int = 0) -> None:
        self.writes: list[bytes] = []
        self.replies = replies or {}
        self.last = 0
        self.stc_after = stc_after
        self.int_polls = 0

    def write(self, data: bytes) -> None:
        self.writes.append(bytes(data))
        self.last = data[0]

    def read(self, count: int) -> bytes:
        if self.last == si.GET_INT_STATUS:
            self.int_polls += 1
            status = 0x80 | (si.STCINT if self.int_polls > self.stc_after else 0)
            return bytes([status] + [0] * (count - 1))
        reply = self.replies.get(self.last, b"\x80")
        return (reply + bytes(count))[:count]


def chip(bus: FakeBus, resets: list | None = None) -> si.Si4705:
    log = resets if resets is not None else []
    return si.Si4705(bus, reset=log.append, sleep=lambda s: None)


class Encoding(unittest.TestCase):
    def test_power_up(self):  # AN332 Command 0x01; board doc: 0x01 0x40 0xB5 / 0xB0
        self.assertEqual(si.cmd_power_up(True), bytes([0x01, 0x40, 0xB5]))
        self.assertEqual(si.cmd_power_up(False), bytes([0x01, 0x40, 0xB0]))

    def test_tune_100mhz(self):  # board doc: 0x20 0x00 0x27 0x10 0x00
        self.assertEqual(si.cmd_tune(100000), bytes([0x20, 0x00, 0x27, 0x10, 0x00]))

    def test_tune_band_edges(self):
        self.assertEqual(si.cmd_tune(87500)[2:4], (8750).to_bytes(2, "big"))
        self.assertEqual(si.cmd_tune(108000)[2:4], (10800).to_bytes(2, "big"))
        with self.assertRaises(ValueError):
            si.cmd_tune(108100)

    def test_set_property_sample_rate(self):  # AN332 Table 30: 0x12 0x00 0x01 0x04 0xBB 0x80
        self.assertEqual(
            si.cmd_set_property(si.DIGITAL_OUTPUT_SAMPLE_RATE, 48000),
            bytes([0x12, 0x00, 0x01, 0x04, 0xBB, 0x80]),
        )

    def test_get_property(self):
        self.assertEqual(si.cmd_get_property(0x1502), bytes([0x13, 0x00, 0x15, 0x02]))

    def test_seek_and_status_args(self):  # SEEKUP bit 3, WRAP bit 2; CANCEL bit 1, INTACK bit 0
        self.assertEqual(si.cmd_seek(True), bytes([0x21, 0x0C]))
        self.assertEqual(si.cmd_seek(False), bytes([0x21, 0x04]))
        self.assertEqual(si.cmd_tune_status(True, True), bytes([0x22, 0x03]))
        self.assertEqual(si.cmd_rds_status(), bytes([0x24, 0x01]))

    def test_digital_format(self):  # AN332 Property 0x0102
        self.assertEqual(si.digital_format(24), 0x0002)
        self.assertEqual(si.digital_format(16), 0x0000)
        self.assertEqual(si.digital_format(24, mono=True, falling=True), 0x0086)
        self.assertEqual(si.FORMAT_I2S_24, 0x0002)


class Parsing(unittest.TestCase):
    def test_rev(self):
        rev = si.parse_rev(bytes([0x80, 0x05, ord("6"), ord("0"), 0, 0, ord("6"), ord("0"), ord("D")]))
        self.assertEqual((rev["part"], rev["firmware"], rev["chip_rev"]), ("Si4705", "6.0", "D"))

    def test_rsq(self):
        r = si.parse_rsq(bytes([0x80, 0, 0x01, 0x80 | 100, 45, 30, 12, 0xFE]))
        self.assertEqual((r["valid"], r["pilot"], r["stereo_blend"], r["rssi"], r["snr"]), (1, True, 100, 45, 30))
        self.assertEqual((r["multipath"], r["freq_offset_khz"]), (12, -2))

    def test_tune_status(self):
        t = si.parse_tune_status(bytes([0x81, 0x81, 0x27, 0x10, 40, 20, 5, 0]))
        self.assertEqual((t["band_limit"], t["valid"], t["frequency_khz"]), (True, 1, 100000))

    def test_rds(self):
        resp = bytes([0x84, 0, 0x01, 3, 0x12, 0x34, 0x05, 0x40, 0xAB, 0xCD, 0x20, 0x41, 0b01_00_10_11])
        r = si.parse_rds(resp)
        self.assertEqual(r["blocks"], (0x1234, 0x0540, 0xABCD, 0x2041))
        self.assertEqual(r["errors"], (1, 0, 2, 3))
        self.assertEqual((r["sync"], r["fifo_used"]), (True, 3))


class Chip(unittest.TestCase):
    def test_err_bit_raises(self):
        bus = FakeBus({si.FM_TUNE_FREQ: b"\xC0"})
        with self.assertRaises(si.Si4705Error):
            chip(bus).command(si.cmd_tune(100000))

    def test_no_cts_times_out(self):
        bus = FakeBus({si.GET_REV: b"\x00"})
        t = [0.0]

        def clock():
            t[0] += 0.1
            return t[0]

        c = si.Si4705(bus, reset=lambda h: None, sleep=lambda s: None, clock=clock)
        with self.assertRaises(si.Si4705Error):
            c.get_rev()

    def test_tune_waits_for_stc(self):
        bus = FakeBus({si.FM_TUNE_STATUS: bytes([0x81, 0x01, 0x27, 0x10, 40, 25, 0, 0])}, stc_after=3)
        result = chip(bus).tune(100000)
        self.assertEqual(result["frequency_khz"], 100000)
        self.assertEqual(bus.int_polls, 4)
        self.assertEqual(bus.writes[0], bytes([0x22, 0x01]))  # a leftover STC is acked first
        self.assertEqual(bus.writes[1], si.cmd_tune(100000))
        self.assertEqual(bus.writes[-1], bytes([0x22, 0x01]))  # INTACK clears STC

    def test_tune_flushes_rds_on_rds_parts(self):
        bus = FakeBus({si.FM_TUNE_STATUS: bytes([0x81, 0x01, 0x27, 0x10, 40, 25, 0, 0])})
        c = chip(bus)
        c.rev = {"part_number": 0x05}
        c.tune(100000)
        self.assertEqual(bus.writes[-1], bytes([0x24, 0x03]))  # MTFIFO | INTACK
        bus.writes.clear()
        c.rev = {"part_number": 0x04}  # Si4704: no RDS, no RDS command
        c.tune(100000)
        self.assertNotIn(si.FM_RDS_STATUS, [w[0] for w in bus.writes])

    def test_seek_start_acks_leftover_stc(self):
        bus = FakeBus()
        chip(bus).seek_start(True)
        self.assertEqual(bus.writes, [bytes([0x22, 0x01]), si.cmd_seek(True)])

    def test_seek_cancel_waits_then_acks(self):
        bus = FakeBus(stc_after=2)
        chip(bus).seek_cancel()
        self.assertEqual(bus.writes[0], bytes([0x22, 0x02]))  # CANCEL without INTACK
        self.assertEqual(bus.writes[-1], bytes([0x22, 0x01]))
        self.assertEqual(bus.int_polls, 3)

    def test_rds_flush_encoding(self):
        self.assertEqual(si.cmd_rds_status(intack=True, flush=True), bytes([0x24, 0x03]))

    def test_rds_fifo_drained(self):
        replies = iter([3, 2, 1])

        class RdsBus(FakeBus):
            def read(self, count):
                if self.last == si.FM_RDS_STATUS:
                    n = next(replies)
                    return bytes([0x80, 0, 1, n, 0, n, 0, 0, 0, 0, 0, 0, 0])[:count]
                return super().read(count)

        sync, groups = chip(RdsBus()).rds_groups()
        self.assertTrue(sync)
        self.assertEqual([g[0][0] for g in groups], [3, 2, 1])

    def test_reset_pulse(self):
        log: list = []
        chip(FakeBus(), log).reset()
        self.assertEqual(log, [False, True])

    def test_configure_sets_digital_format_and_deemphasis(self):
        bus = FakeBus()
        c = chip(bus)
        c.rev = {"part_number": 0x05}
        c.configure("E")
        sets = {(w[2] << 8 | w[3]): (w[4] << 8 | w[5]) for w in bus.writes if w[0] == si.SET_PROPERTY}
        self.assertEqual(sets[si.DIGITAL_OUTPUT_FORMAT], 0x0002)
        self.assertEqual(sets[si.FM_DEEMPHASIS], 1)  # 50 us
        self.assertEqual(sets[si.FM_RDS_CONFIG], 0xAA01)
        self.assertNotIn(si.DIGITAL_OUTPUT_SAMPLE_RATE, sets)  # only with clocks running


class RecordingChip:
    """Stands in for si4705.Si4705 inside the tuner adapter."""

    def __init__(self, fail_rev: bool = False) -> None:
        self.calls: list = []
        self.fail_rev = fail_rev

    def __getattr__(self, name):
        def call(*args, **kwargs):
            self.calls.append((name, args))
            if name == "get_rev":
                if self.fail_rev:
                    raise si.Si4705Error("no ACK")
                return {"part_number": 0x05, "part": "Si4705"}
            if name in ("tune", "tune_status"):
                return {"frequency_khz": args[0] if args and isinstance(args[0], int) and args[0] > 1000 else 100000, "valid": 1}
            return None

        return call


class TunerOrder(unittest.TestCase):
    def make(self, fail_rev=False):
        rec = RecordingChip(fail_rev)
        return Si4705Tuner(lambda: "E", chip_factory=lambda: rec), rec

    def test_boot_order(self):
        tuner, rec = self.make()
        tuner.boot(100000)
        names = [c[0] for c in rec.calls]
        self.assertEqual(names, ["reset", "power_up", "get_rev", "configure", "tune", "set_sample_rate"])
        self.assertEqual(rec.calls[-1][1], (48000,))

    def test_sample_rate_zero_before_clocks_stop_and_shutdown(self):
        tuner, rec = self.make()
        tuner.boot(100000)
        rec.calls.clear()
        tuner.clocks_stopping()
        self.assertEqual(rec.calls, [("set_sample_rate", (0,))])
        tuner.clocks_started()
        self.assertEqual(rec.calls[-1], ("set_sample_rate", (48000,)))
        rec.calls.clear()
        self.assertTrue(tuner.shutdown())
        self.assertEqual([c[0] for c in rec.calls], ["set_sample_rate", "power_down", "hold_reset"])
        self.assertFalse(tuner.running())

    def test_no_answer_holds_reset(self):
        from backend.services.tuners import TunerNotFound

        tuner, rec = self.make(fail_rev=True)
        with self.assertRaises(TunerNotFound):
            tuner.boot(100000)
        self.assertEqual(rec.calls[-1][0], "hold_reset")
        self.assertNotIn("set_sample_rate", [c[0] for c in rec.calls])


class ReviewFixes(unittest.TestCase):
    def test_valid_khz_rounds_to_10khz(self):
        from backend.services.radio import valid_khz

        self.assertEqual(valid_khz(93555), 93560)
        self.assertEqual(valid_khz(93554), 93550)
        self.assertEqual(valid_khz(100000), 100000)

    def test_overlay_board_ignores_comments(self):
        import tempfile

        from backend.services.leds import radio_overlay_board

        with tempfile.NamedTemporaryFile("w", suffix=".txt") as fh:
            fh.write("#dtoverlay=adau7002-simple,card-name=si4705\n")
            fh.flush()
            self.assertIsNone(radio_overlay_board((fh.name,)))
            fh.write("dtoverlay=adau7002-simple,card-name=si4705\n")
            fh.flush()
            self.assertEqual(radio_overlay_board((fh.name,)), "si4705")

    def test_tuner_seek_cancel_after_stop_opens_nothing(self):
        opened = []
        t = Si4705Tuner(lambda: "E", chip_factory=lambda: opened.append(1))
        t.seek_cancel()
        self.assertEqual(opened, [])

    def test_probe_leaves_owned_pins_alone(self):
        from unittest import mock

        with mock.patch.object(si, "i2c_kernel_bus_present", return_value=True), \
             mock.patch.object(si, "_pins_are_inputs", return_value=False), \
             mock.patch.object(si, "I2cDevBus") as bus:
            self.assertIsNone(si.probe())
            bus.assert_not_called()


if __name__ == "__main__":
    unittest.main()
