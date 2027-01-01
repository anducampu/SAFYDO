"""AirPlay and Spotify Connect: what the receivers say, and who plays when.

Run from the repo root: python3 -m unittest tests.test_cast
"""

from __future__ import annotations

import base64
import os
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from backend.services import cast as mod
from backend.services import restream
from backend.services.player import PlayerService

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "cast_event.sh"


def item(kind: str, code: str, text: str | None = None) -> bytes:
    head = f"<item><type>{kind.encode().hex()}</type><code>{code.encode().hex()}</code><length>{len(text or '')}</length>"
    if text is None:
        return (head + "</item>\n").encode()
    return f'{head}\n<data encoding="base64">\n{base64.b64encode(text.encode()).decode()}</data></item>\n'.encode()


class Events(unittest.TestCase):
    def test_airplay_in_pieces(self) -> None:
        said = (item("ssnc", "pbeg") + item("ssnc", "snam", "Ana's iPhone") + item("core", "asar", "Björk") + item("core", "minm", "Jóga")
                + item("core", "asal", "Homogenic") + item("ssnc", "pfls") + item("ssnc", "prsm") + item("ssnc", "pend"))
        want = [("begin", ""), ("client", "Ana's iPhone"), ("artist", "Björk"), ("title", "Jóga"), ("paused", ""), ("playing", ""), ("end", "")]
        for size in (1, 7, 100, len(said)):
            got, rest = [], b""
            for i in range(0, len(said), size):
                events, rest = mod.airplay_events(rest + said[i:i + size])
                got += events
            self.assertEqual(got, want)

    def test_rubbish_does_not_pile_up(self) -> None:
        for reader in mod.READERS.values():
            self.assertLessEqual(len(reader(b"x" * 500_000)[1]), mod.EVENT_MAX)

    def test_spotify_script(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out, script = Path(tmp) / "spotify.events", Path(tmp) / "event.sh"
            script.write_text(SCRIPT.read_text().replace("/run/audio-player/cast", tmp))

            def said(**env) -> list:
                out.write_bytes(b"")
                subprocess.run(["sh", str(script)], env={"PATH": os.environ["PATH"], **env}, check=True, timeout=10)
                return mod.spotify_events(out.read_bytes())[0]

            self.assertEqual(said(PLAYER_EVENT="track_changed", NAME='He said "hi" $(id)', ARTISTS="Ana\nBjörk"),
                             [("artist", "Ana,Björk"), ("title", 'He said "hi" $(id)')])
            self.assertEqual(said(PLAYER_EVENT="track_changed", NAME="Episode 1", SHOW_NAME="A show"), [("artist", "A show"), ("title", "Episode 1")])
            self.assertEqual(said(PLAYER_EVENT="playing"), [("begin", ""), ("playing", "")])
            self.assertEqual(said(PLAYER_EVENT="volume_changed"), [])
            # A receiver that crashed says goodbye, also in the middle of a sentence.
            for kind, half in (("spotify", b"play"), ("airplay", item("core", "minm", "Half a ti")[:-40])):
                pipe = Path(tmp) / f"{kind}.events"
                pipe.write_bytes(b"")
                subprocess.run(["sh", str(script), "gone", kind], check=True, timeout=10)
                self.assertEqual(mod.READERS[kind](pipe.read_bytes())[0], [("end", "")])
                rest = mod.READERS[kind](half)[1]
                if kind == "airplay":
                    self.assertEqual(mod.READERS[kind](rest + pipe.read_bytes())[0], [("end", "")])


class Playing(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.on = {"airplay", "spotify"}
        self.props: dict = {}
        self.kicked: list[str] = []
        self.player = PlayerService(Path(tmp.name), Path(tmp.name), Path(tmp.name) / "none.sock", {}.get, lambda k, v: None)
        self.mpv = SimpleNamespace(
            available=lambda: True, loaded_at=0.0, get_property_safe=lambda k, d=None: self.props.get(k, d), set_property=self.props.__setitem__,
            load=lambda path, mode: self.props.update(path=path), stop=lambda: self.props.update(path=None),
            pause=lambda on: self.props.update(pause=on), command=lambda *a: None)
        self.player.mpv = self.mpv
        self.player.refresh_audio_filters = self.player.enforce_mute = lambda: None
        self.player.status = lambda: {}
        self.cast = self.player.cast = mod.Cast(self.player, Path(tmp.name), lambda k: k in self.on)
        self.cast._kick = self.kicked.append
        ready = mock.patch("backend.services.audio_verify.ensure_playback_ready", lambda *a: None)
        ready.start()
        self.addCleanup(ready.stop)
        nap = mock.patch.object(mod.time, "sleep", lambda s: None)
        nap.start()
        self.addCleanup(nap.stop)
        self.station = {"source": "stream", "url": "http://x/", "meta": {"name": "X"}}
        self.player._put_state(self.station)
        self.props["path"] = "http://x/"

    def begin(self, kind: str = "airplay") -> None:
        self.cast.on_event(kind, "begin")

    def before(self) -> dict:
        return {k: self.player.saved_state().get(k) for k in self.station}

    def settle(self) -> None:
        for t in threading.enumerate():
            if t.name.startswith("cast-"):
                t.join(5)

    def test_switched_off_while_it_starts(self) -> None:
        ran: list[tuple] = []
        starting, go_on = threading.Event(), threading.Event()

        def run(*args, **_kw):
            if args[1] == "start":
                starting.set()
                go_on.wait(5)
            ran.append(args[1:])
            return SimpleNamespace(returncode=0, stderr="")

        self.on = {"airplay"}
        with mock.patch.object(self.cast, "_run", run), mock.patch.object(self.cast, "installed", lambda k: True), \
             mock.patch.object(self.cast, "_prepare", lambda k: False):
            first = threading.Thread(target=self.cast.apply)
            first.start()
            self.assertTrue(starting.wait(5))
            self.on = set()
            second = threading.Thread(target=self.cast.apply)
            second.start()
            second.join(0.1)
            go_on.set()
            first.join(5)
            second.join(5)
        unit = mod.unit("airplay")
        self.assertEqual([a for a in ran if a[1] == unit and a[0] in ("start", "stop")], [("start", unit), ("stop", unit)])

    def test_takes_over_and_leaves(self) -> None:
        self.begin()
        self.cast.on_event("airplay", "artist", "Björk")
        self.cast.on_event("airplay", "title", "Jóga\x07")
        self.assertEqual((self.props["path"], self.props["force-media-title"]), (mod.audio_fifo("airplay"), "Björk - Jóga"))
        self.assertEqual(self.props["options/demuxer"], "rawaudio")
        self.assertEqual(self.player.saved_state()["source"], "cast")
        self.assertFalse(self.player._is_live())  # so: no recording
        with self.assertRaises(ValueError):
            self.player.pause()
        self.cast.on_event("airplay", "end")
        self.assertIsNone(self.props["path"])
        self.assertEqual(self.props["options/demuxer"], "")  # the next station isn't read as PCM
        self.assertEqual(self.before(), self.station)
        self.assertTrue(self.player.stopped())  # a speaker that reconnects starts nothing
        self.assertEqual(self.kicked, [])

    def test_something_else_is_chosen(self) -> None:
        self.begin()
        self.player._leave_radio()
        self.settle()
        self.assertEqual((self.cast.active, self.kicked, self.before()), (None, ["airplay"], self.station))
        self.assertFalse(self.player.stopped())
        self.cast.on_event("airplay", "end")  # the phone notices late
        self.assertEqual(self.props["path"], mod.audio_fifo("airplay"))  # the new source is not stopped

    def test_one_phone_after_another(self) -> None:
        self.begin()
        self.begin("spotify")
        self.settle()
        self.assertEqual((self.cast.active, self.kicked), ("spotify", ["airplay"]))
        self.cast.on_event("spotify", "end")
        self.assertEqual(self.before(), self.station)

    def test_a_new_mpv_goes_on_with_the_phone(self) -> None:
        self.assertIsNone(self.player._resume_last() if self.player._put_state({"source": "cast"}) else None)
        self.begin()
        self.props = {}
        self.mpv.set_property = self.props.__setitem__
        self.assertIsNotNone(self.player._resume_last())
        self.assertEqual(self.props["path"], mod.audio_fifo("airplay"))

    def test_after_a_backend_restart(self) -> None:
        self.begin()
        again = mod.Cast(self.player, Path("/"), lambda k: True)
        again.adopt()
        self.assertEqual(again.active, "airplay")
        self.props["path"] = None  # a power cut
        again = mod.Cast(self.player, Path("/"), lambda k: True)
        again.adopt()
        self.assertEqual((again.active, self.before()), (None, self.station))
        self.assertTrue(self.player.stopped())

    def test_forgotten_on_pause(self) -> None:
        self.begin()
        self.cast.on_event("airplay", "paused")
        self.assertTrue(self.cast.brief()["paused"])
        self.cast._paused_at -= mod.PAUSED_MAX_S + 1
        os.write(self.cast._wake_w, b"x")
        self.cast._look()
        self.settle()
        self.assertEqual((self.cast.active, self.kicked, self.props["path"]), (None, ["airplay"], None))

    def test_switched_off(self) -> None:
        self.on.clear()
        self.begin()
        self.assertIsNone(self.cast.active)

    def test_program_without_its_user_is_not_installed(self) -> None:
        with mock.patch.object(mod.os, "access", lambda *a: True):
            with mock.patch.object(mod.pwd, "getpwnam", side_effect=KeyError("no user")):
                self.assertFalse(self.cast.installed("airplay"))
            with mock.patch.object(mod.pwd, "getpwnam", lambda _n: None):
                self.assertTrue(self.cast.installed("airplay"))

    def test_never_sent_on(self) -> None:
        self.begin()
        sender = restream.Restream.__new__(restream.Restream)
        sender.player, sender._filters, sender._title = self.player, lambda _e: [], lambda _p: ""
        self.assertEqual(sender.look(False)["kind"], "none")


if __name__ == "__main__":
    unittest.main()
