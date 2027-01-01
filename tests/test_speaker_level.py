"""A speaker that comes back at a level of its own gets the user's level again
(Boombox 3 after a crash of the Bluetooth chip, 2026-12-27).

Run from the repo root: python3 -m unittest tests.test_speaker_level
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import player as mod

MAC = "02:00:00:00:00:01"


class SpeakerLevel(unittest.TestCase):
    def setUp(self) -> None:
        self.now, self.link, self.hw, self.takes = 1000.0, "fd1", 7, True
        self.wired = False
        self.cfg = {
            "bluetooth.primary_mac": MAC, "audio.volume": "7", "audio.volume_follow_hardware": "true",
            "audio.speaker_volume_mac": MAC,
        }
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.player = mod.PlayerService(Path(tmp.name), Path(tmp.name), Path(tmp.name) / "none.sock",
                                        self.cfg.get, self.cfg.__setitem__)

        def put(_mac, level):
            if self.link and self.takes:
                self.hw = level
            return bool(self.link)

        for name, value in (
            ("read_hw_volume", lambda _m: self.hw if self.link else None), ("set_hw_volume", put),
            ("transport_path_for_mac", lambda _m: self.link), ("print", lambda *a, **k: None),
        ):
            p = mock.patch.object(mod, name, value, create=True)
            p.start()
            self.addCleanup(p.stop)
        for target, name, value in ((mod.time, "monotonic", lambda: self.now), (mod.wired, "active", lambda _g: self.wired)):
            p = mock.patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.look(30)  # an ordinary link, long settled

    def look(self, later: float = 0.5) -> None:
        self.now += later
        self.player.sync_hw_volume_if_enabled()
        self.now += 0.01
        self.player.sync_hw_volume_if_enabled()

    def reconnect(self, level: int, seen_gone: bool = True) -> None:
        if seen_gone:
            self.link = None
            self.look()
        self.link, self.hw = "fd2", level

    def test_comes_back_loud(self) -> None:
        self.look(30)
        for seen_gone in (True, False):  # a quick recovery can go unseen
            with self.subTest(seen_gone=seen_gone):
                self.link, self.hw = "fd1", 7
                self.look(30)
                self.reconnect(60, seen_gone)
                self.look()
                self.assertEqual((self.hw, self.cfg["audio.volume"]), (7, "7"))
                self.hw = 60  # it says so a second time
                self.look(1)
                self.assertEqual((self.hw, self.cfg["audio.volume"]), (7, "7"))
                self.look(30)
                self.assertEqual((self.hw, self.cfg["audio.volume"]), (7, "7"))

    def test_buttons_still_work(self) -> None:
        self.reconnect(60)
        self.look()
        self.look(30)
        self.hw = 25
        self.look()
        self.assertEqual((self.hw, self.cfg["audio.volume"]), (25, "25"))

    def test_level_set_by_the_user_while_it_settles(self) -> None:
        self.wired = True
        self.look()
        self.reconnect(60)
        self.player.note_speaker_level(MAC, 25)
        self.hw = 25
        self.look()
        self.assertEqual(self.hw, 25)

    def test_slider_moved_while_it_settles(self) -> None:
        self.reconnect(60)
        self.look()
        self.cfg["audio.volume"], self.hw = "30", 30
        self.look(1)
        self.assertEqual(self.hw, 30)

    def test_a_speaker_that_does_not_listen_shows_its_real_level(self) -> None:
        self.takes = False
        self.reconnect(60)
        self.look()
        self.look(30)
        self.assertEqual(self.cfg["audio.volume"], "60")

    def test_next_to_a_wired_output(self) -> None:
        self.wired, self.hw = True, 48
        self.look(30)
        self.reconnect(81)
        self.look()
        self.assertEqual((self.hw, self.cfg["audio.volume"]), (48, "7"))
        self.look(30)
        self.hw = 55  # its own slider or its buttons
        self.look()
        self.reconnect(81)
        self.look()
        self.assertEqual(self.hw, 55)


if __name__ == "__main__":
    unittest.main()
