"""Stream settings: ranges, mpv flags, and asking ffmpeg only once per boot.

Run from the repo root: python3 -m unittest tests.test_stream_settings
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from backend.services import stream_settings as ss


class Settings(unittest.TestCase):
    def test_ranges(self) -> None:
        self.assertEqual(ss.validate({"cache_secs": "120", "prebuffer_on_start": "yes"}),
                         {"cache_secs": 120, "prebuffer_on_start": True})
        for wrong in ({"cache_secs": 5}, {"retries": "many"}, {"nope": 1}, {"user_agent": "a\nb"}, {"user_agent": "x" * 201},
                      {"output_buffer": float("nan")}):
            with self.assertRaises(ValueError, msg=str(wrong)):
                ss.validate(wrong)

    def test_a_bad_file_still_plays(self) -> None:
        self.assertEqual(ss.read({"stream.cache_secs": "lots", "audio.output_buffer": 99}.get), ss.defaults())

    def test_flags(self) -> None:
        with mock.patch.object(ss, "ffmpeg_has_max_retries", lambda: True):
            flags = ss.mpv_flags(ss.defaults())
        self.assertIn("--cache-pause-initial=no", flags)
        self.assertIn("--alsa-buffer-time=500000", flags)
        self.assertIn("--alsa-periods=20", flags)
        self.assertTrue(any("reconnect_max_retries=-1" in f for f in flags))

    def test_ffmpeg_is_asked_once_per_boot(self) -> None:
        asked = []

        def run(*a, **k):
            asked.append(a)
            return SimpleNamespace(stdout="  -reconnect_max_retries <int>")

        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.object(ss, "Path", lambda p: Path(str(p).replace("/run/audio-player", tmp))), \
                mock.patch.object(ss.shutil, "which", lambda _: __file__), mock.patch.object(ss.subprocess, "run", run):
            for _ in range(3):  # each mpv start is a new process: no lru_cache there
                ss.ffmpeg_has_max_retries.cache_clear()
                self.assertTrue(ss.ffmpeg_has_max_retries())
        ss.ffmpeg_has_max_retries.cache_clear()
        self.assertEqual(len(asked), 1)


if __name__ == "__main__":
    unittest.main()
