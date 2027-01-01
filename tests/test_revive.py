"""A source nobody stopped comes back; one that was stopped does not.

Run from the repo root: python3 -m unittest tests.test_revive
"""

import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.services import player as pl
from backend.services import revive
from backend.services.mpv import MpvError


class Coming(unittest.TestCase):
    def setUp(self) -> None:
        self.pid = 1
        self.now, self.props, self.plays, self.works = 1000.0, {}, [], False
        for name, new in (("monotonic", lambda: self.now), ("sleep", lambda s: None)):
            p = mock.patch.object(revive.time, name, new)
            p.start()
            self.addCleanup(p.stop)
        silent = mock.patch("builtins.print")
        silent.start()
        self.addCleanup(silent.stop)
        self.p = mock.Mock(stopped_at=0.0, picked_at=0.0)
        self.p.mpv.loaded_at = 0.0
        self.p.mpv.get_property_safe.side_effect = lambda n, d=None: self.pid if n == "pid" else self.props.get(n, d)
        self.p.cut_off.side_effect = lambda: self.props.get("eof", False)
        self.p.is_radio.return_value = True
        self.p.resume_last.side_effect = self.play
        self.ready = True
        self.r = revive.Revive(self.p, lambda: self.ready, lambda: False)

    def play(self) -> dict:
        self.plays.append(self.now)
        self.p.mpv.loaded_at = self.now
        self.props = {"idle-active": False, "time-pos": 0.0} if self.works else {"idle-active": True}
        return {}

    def run_for(self, seconds: int) -> None:
        for _ in range(seconds // revive.TICK_S):
            self.now += revive.TICK_S
            if "time-pos" in self.props and not self.props.get("eof"):
                self.props["time-pos"] += revive.TICK_S
            self.r.tick()

    def test_a_station_that_was_cut_off(self) -> None:
        self.works = True
        self.play()
        self.run_for(60)
        self.assertEqual(len(self.plays), 1)
        self.works, self.props["eof"] = False, True
        self.run_for(300)
        self.assertIn(len(self.plays), range(5, 10))  # again and again, further apart
        self.works = True
        self.run_for(70)
        n = len(self.plays)
        self.run_for(300)
        self.assertEqual(len(self.plays), n)

    def test_stop_is_the_last_word(self) -> None:
        self.works = True
        self.play()
        self.run_for(60)
        self.p.stopped_at, self.props = self.now, {"idle-active": True}
        self.run_for(300)
        self.assertEqual(len(self.plays), 1)

    def test_a_pick_that_never_played_is_left(self) -> None:
        self.play()
        self.run_for(300)
        self.assertEqual(len(self.plays), 1)
        self.r.expect()  # but not one the box resumed after a power cut
        self.run_for(300)
        self.assertGreater(len(self.plays), 3)

    def test_a_file_that_ended(self) -> None:
        self.works, self.p.is_radio.return_value = True, False
        self.play()
        self.run_for(60)
        self.props = {"idle-active": True}
        self.run_for(300)
        self.assertEqual(len(self.plays), 1)

    def test_mpv_crashed(self) -> None:
        self.works, self.p.is_radio.return_value = True, False
        self.props = {"idle-active": False, "time-pos": 5.0}  # playing since before this backend started
        self.run_for(30)
        self.pid, self.props = 2, {"idle-active": True}
        self.run_for(30)
        self.assertEqual(len(self.plays), 1)
        self.props["pause"] = True  # paused by the user, and mpv crashes again
        for _ in range(4):
            self.now += 3
            self.r.tick()
        self.pid, self.props = 3, {"idle-active": True}
        self.run_for(300)
        self.assertEqual(len(self.plays), 1)

    def test_waits_for_the_speaker(self) -> None:
        self.works = True
        self.play()
        self.run_for(60)
        self.props, self.ready = {"idle-active": True}, False
        self.run_for(300)
        self.assertEqual(len(self.plays), 1)
        self.ready = True
        self.run_for(6)
        self.assertEqual(len(self.plays), 2)


class Player(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.p = pl.PlayerService(self.dir, self.dir, self.dir / "sock", {}.get, mock.Mock())
        self.p.mpv = self.mpv = mock.Mock(loaded_at=0.0)
        self.mpv.version.return_value = (0, 40)
        self.mpv.get_property_safe.side_effect = lambda n, d=None: {"pid": 1}.get(n, d)
        self.p.status = dict

    def test_stop_while_the_speaker_connects(self) -> None:
        with mock.patch.object(pl, "ensure_playback_ready", lambda *a: self.p.stop()), self.assertRaises(MpvError):
            self.p._make_ready()

    def test_stop_does_not_wait_for_a_resume(self) -> None:
        held, let_go = threading.Event(), threading.Event()

        def resume() -> None:
            with self.p._play_lock:
                held.set()
                let_go.wait(20)

        t = threading.Thread(target=resume)
        t.start()
        held.wait()
        begun = time.monotonic()
        self.p.stop()
        self.assertLess(time.monotonic() - begun, 5)
        let_go.set()
        t.join()

    def test_the_newer_choice_wins(self) -> None:
        def slow(*a) -> None:
            with mock.patch.object(pl, "ensure_playback_ready"):
                self.p._make_ready()  # another one, meanwhile

        with mock.patch.object(pl, "ensure_playback_ready", slow), self.assertRaises(MpvError):
            self.p._make_ready()

    def test_a_reconnect_does_not_beat_a_choice(self) -> None:
        """Connecting the speaker for a play sets off the resume, too."""
        refused = []

        def connecting(*a) -> None:
            with mock.patch.object(self.p, "_resume_last", lambda spot: self.p._make_ready()):
                try:
                    self.p.resume_last()
                except MpvError:
                    refused.append(1)

        with mock.patch.object(pl, "ensure_playback_ready", connecting):
            self.p._make_ready()
        self.assertEqual(refused, [1])

    def test_a_stop_is_remembered_by_the_next_backend(self) -> None:
        self.p.stop()
        again = pl.PlayerService(self.dir, self.dir, self.dir / "sock", {}.get, mock.Mock())
        self.assertFalse(again.stopped())
        again.recall_stop()
        self.assertTrue(again.stopped())
        again.mpv._tell_source("x")  # started since: that Stop is over
        self.assertFalse(again.stopped() or again.stop_marker.exists())

    def test_a_stop_outlives_a_reboot(self) -> None:
        for left in ("another-boot 99999999.0", ""):  # the old clock was far ahead; a write cut short
            self.p.stop_marker.write_text(left)
            again = pl.PlayerService(self.dir, self.dir, self.dir / "sock", {}.get, mock.Mock())
            again.recall_stop()
            self.assertTrue(again.stopped())
            again.mpv._tell_source("x")
            self.assertFalse(again.stopped() or again.stop_marker.exists())

    def test_what_mpv_says_of_a_station(self) -> None:
        self.p._put_state({"source": "stream", "url": "http://x", "meta": {}})
        for size, seekable, partially, radio in (
                (None, True, True, True),  # Icecast, seekable in the cache only
                (497, False, False, True),  # HLS after its connection ended (RNE, on the 3 A+)
                (497, True, True, True),  # HLS while it plays
                (9_000_000, True, False, False)):  # a pasted address of a file
            told = {"file-size": size, "seekable": seekable, "partially-seekable": partially, "path": "http://x", "eof-reached": True}
            self.mpv.get_property_safe.side_effect = lambda n, d=None, told=told: told.get(n, d)
            self.assertEqual((self.p.is_radio(), self.p.cut_off()), (radio, radio), told)

    def test_a_gain_that_mpv_missed(self) -> None:
        self.p.enforce_mute()
        self.mpv.set_property.side_effect = TimeoutError
        self.p.set_gain("fade", -40)
        self.mpv.set_property.side_effect = None
        self.mpv.set_property.reset_mock()
        self.p.enforce_mute()
        self.p.enforce_mute()
        self.mpv.set_property.assert_called_once_with("volume-gain", -40.0)

    def test_the_same_state_is_not_written_again(self) -> None:
        self.p._write_state(source="stream", url="http://x", meta={})
        before = self.p.state_file.stat().st_mtime_ns, self.p.state_file.stat().st_ino
        self.p._write_state(source="stream", url="http://x", meta={})
        self.assertEqual((self.p.state_file.stat().st_mtime_ns, self.p.state_file.stat().st_ino), before)
        self.p._write_state(source="stream", url="http://y", meta={})
        self.assertEqual(self.p.saved_state()["url"], "http://y")


if __name__ == "__main__":
    unittest.main()
