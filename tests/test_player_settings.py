"""A saved 0 is a choice, not a missing value."""

import unittest
from unittest import mock

from backend.services.player import REWIND_DEFAULT_MIN, TITLE_BACK_BYTES, PlayerService


class Zero(unittest.TestCase):
    def player(self, cfg: dict, wired: bool = False) -> PlayerService:
        p = object.__new__(PlayerService)
        p._cfg_get, p.mpv = cfg.get, mock.Mock()
        p._wired_output_on = lambda: wired
        p._rewind_path, p._rewind_bps, p._rewind_source = "http://x/a", 24000.0, "measured"
        p._rewind_budget, p._rewind_stale = 14_400_000, False
        return p

    def test_rewind_off(self) -> None:
        p = self.player({"audio.rewind_minutes": 0})
        self.assertEqual(p.rewind_minutes(), 0)
        # Not 0: mpv would never show the next song's title (test_titles.py).
        self.assertEqual(p.apply_rewind({"path": "http://x/a"}), 720_000)
        p.mpv.set_property.assert_called_once_with("demuxer-max-back-bytes", 720_000)
        p.apply_rewind({"path": "http://x/a"})
        self.assertEqual(p.mpv.set_property.call_count, 1)  # not again every second

    def test_rewind_off_low_bitrate(self) -> None:
        p = self.player({"audio.rewind_minutes": 0})
        p._rewind_bps = 6600.0
        self.assertEqual(p.apply_rewind({"path": "http://x/a"}), TITLE_BACK_BYTES)

    def test_rewind_not_set(self) -> None:
        for cfg in ({}, {"audio.rewind_minutes": "x"}):
            self.assertEqual(self.player(cfg).rewind_minutes(), REWIND_DEFAULT_MIN)

    def test_volume(self) -> None:
        self.assertEqual(self.player({"audio.volume": 0})._volume_config(), 0)
        self.assertEqual(self.player({"outputs.wired_volume": 0}, True)._volume_config(), 0)
        self.assertEqual((self.player({})._volume_config(), self.player({}, True)._volume_config()), (80, 60))


if __name__ == "__main__":
    unittest.main()
