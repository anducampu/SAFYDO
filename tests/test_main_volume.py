"""The main volume never reaches the FM transmitter (main_volume.py).

Run from the repo root: python3 -m unittest tests.test_main_volume
"""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest import mock

from backend.services import fmtx, main_volume, wired
from backend.services.codec_zero import DEFAULTS as CODEC_DEFAULTS
from backend.services.codec_zero import mixer_commands
from backend.services.outputs import bt_levels, bt_pan_levels


class Curve(unittest.TestCase):
    def test_mpv_curve(self):
        self.assertEqual(main_volume.to_db(100), 0.0)
        self.assertAlmostEqual(main_volume.to_db(50), -18.06, places=2)
        self.assertIsNone(main_volume.to_db(0))

    def test_softvol_steps(self):
        self.assertEqual(main_volume.softvol_value(0.0), 180)
        self.assertEqual(main_volume.softvol_value(-18.0), 144)
        self.assertEqual(main_volume.softvol_value(None), 0)
        self.assertEqual(main_volume.softvol_value(-200.0), 0)

    def test_wired_db_only_while_split(self):
        cfg = {"audio.volume": "50", "outputs.wired_volume": "50"}.get
        with mock.patch.object(main_volume, "split", return_value=False):
            self.assertEqual(main_volume.wired_db(cfg), 0.0)
        with mock.patch.object(main_volume, "split", return_value=True), \
             mock.patch.object(wired, "active", return_value=True):
            self.assertAlmostEqual(main_volume.wired_db(cfg), -18.06, places=2)


class FmVolume(unittest.TestCase):
    def test_default_is_full(self):
        s = fmtx.validate({})
        self.assertEqual(s["volume"], 100)
        self.assertEqual(fmtx.effective_gain(s), 0.0)

    def test_volume_adds_to_gain_and_clamps(self):
        self.assertEqual(fmtx.effective_gain(fmtx.validate({"volume": 50, "gain_db": 3})), -15.1)
        self.assertEqual(fmtx.effective_gain(fmtx.validate({"volume": 0})), -60.0)
        self.assertEqual(fmtx.effective_gain(fmtx.validate({"volume": 1, "gain_db": -24})), -60.0)

    def test_volume_is_live_and_in_args(self):
        self.assertIn("volume", fmtx.LIVE_KEYS)
        args = fmtx.txengine_args(fmtx.validate({"volume": 50}))
        self.assertIn("--gain=-18.1", args)

    def test_bad_volume_refused(self):
        with self.assertRaises(ValueError):
            fmtx.validate({"volume": 101})


class Bluetooth(unittest.TestCase):
    def test_no_main_is_the_plain_balance(self):
        self.assertEqual(bt_levels(30, 0.0), bt_pan_levels(30))

    def test_main_lowers_both_sides(self):
        left, right = bt_levels(0, -20.0)
        self.assertEqual(left, right)
        self.assertEqual(left, round(127 * 2 ** (-2)))

    def test_zero_is_silent(self):
        self.assertEqual(bt_levels(0, None), (0, 0))


class CodecZero(unittest.TestCase):
    def s(self, **over):
        s = dict(CODEC_DEFAULTS)
        s.update({"line_out": True, "speaker": True, "line_out_db": -8.0, "speaker_db": 0.0, "line_out_pan": 0, "line_in_db": -4.5})
        s.update(over)
        return s

    def test_main_added_to_both(self):
        cmds = mixer_commands(self.s(), None, -10.0)
        self.assertIn("sset 'Headphone' -18dB,-18dB", cmds)
        self.assertIn("sset 'Lineout' -10dB", cmds)

    def test_under_the_floor_switches_off(self):
        cmds = mixer_commands(self.s(), None, -60.0)
        self.assertIn("cset name='Headphone Switch' off,off", cmds)
        self.assertIn("cset name='Lineout Switch' off", cmds)

    def test_zero_switches_both_off(self):
        cmds = mixer_commands(self.s(), None, None)
        self.assertIn("cset name='HP Jack Switch' off", cmds)
        self.assertIn("cset name='Lineout Switch' off", cmds)

    def test_unchanged_without_main(self):
        self.assertEqual(mixer_commands(self.s(), None), mixer_commands(self.s(), None, 0.0))


class UsbRoute(unittest.TestCase):
    CARD = {"index": 3, "usbid": "1234:abcd", "id": "DAC", "dev": 0, "name": "DAC", "stream": ""}

    def sinks(self, fm_on: bool, has_mixer: bool) -> list[str]:
        cfg = {"usb_audio.enabled": "true", "usb_audio.bits": "0"}.get
        mark = mock.MagicMock(spec=Path)
        mark.exists.return_value = fm_on
        with mock.patch.object(wired, "usb_card", return_value=self.CARD), \
             mock.patch.object(wired, "usb_choice", return_value=(0, "")), \
             mock.patch.object(wired, "usb_has_mixer", return_value=has_mixer), \
             mock.patch.object(wired, "FMTX_MARK", mark):
            return wired.sinks(cfg)

    def test_softvol_only_for_a_card_without_mixer_while_fm_is_on(self):
        self.assertEqual(self.sinks(True, False), ["safydo_usbvol:CARD=DAC,DEV=0,FORMAT=unchanged"])
        self.assertEqual(self.sinks(True, True), ["plughw:CARD=DAC,DEV=0"])
        self.assertEqual(self.sinks(False, False), ["plughw:CARD=DAC,DEV=0"])


if __name__ == "__main__":
    unittest.main()
