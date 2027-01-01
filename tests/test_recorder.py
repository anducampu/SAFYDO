"""Where recordings go: the folder on the USB drive, and what happens when it is pulled.

Run from the repo root: python3 -m unittest tests.test_recorder
"""

from __future__ import annotations

import http.server
import json
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.services import recorder as rec
from backend.services.mpv import MpvClient


class Where(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.usb = self.dir / "usb"
        self.usb.mkdir()
        self.state = self.dir / "state"
        self.state.mkdir()
        self.there = True
        self.cfg = {"recording.usb_folder": "Music/Radio", "paths.usb_mount": str(self.usb)}
        self.player = mock.Mock()
        self.r = rec.Recorder(self.player, self.state, self.cfg.get)
        self.r.usb_mount = lambda: self.usb if self.there else None

    def test_folder_names(self) -> None:
        self.assertEqual(rec.clean_folder(" /Music\\Radio// "), "Music/Radio")
        self.assertEqual(rec.clean_folder(""), "SAFYDO Recordings")
        self.assertEqual(rec.clean_folder("007/"), "007")  # as main.py stores it
        self.assertEqual(rec.clean_folder("Înregistrări/ﾗｼﾞｵ 2026"), "Înregistrări/ﾗｼﾞｵ 2026")
        for bad in ("../etc", "a/../../b", ".hidden", "a:b", "a\nb", "x" * 201, "/".join(["abcdefgh"] * 90)):
            with self.assertRaises(rec.RecorderError, msg=bad):
                rec.clean_folder(bad)

    def test_usb_then_main_drive(self) -> None:
        for location in ("auto", "usb"):
            self.there = True
            self.assertEqual(self.r.ready_dir(location), self.usb / "Music/Radio")
            self.there = False
            self.assertEqual(self.r.ready_dir(location), self.r.sd_dir)
        self.there = True
        self.assertEqual(self.r.ready_dir("sd"), self.r.sd_dir)
        self.assertEqual(list((self.usb / "Music/Radio").iterdir()), [])  # the trial leaves nothing

    def test_dead_or_write_protected_drive(self) -> None:
        with mock.patch.object(rec.os, "fsync", side_effect=OSError(5, "I/O error")):
            self.assertEqual(self.r.ready_dir(), self.r.sd_dir)
        with mock.patch.object(rec.os, "fsync", side_effect=OSError(28, "full")):
            self.assertEqual(self.r.ready_dir(), self.usb / "Music/Radio")  # full is said, not hidden

    def test_a_link_out_of_the_drive_is_not_followed(self) -> None:
        (self.usb / "Music").symlink_to(self.dir)
        self.assertEqual(self.r.target_dir(), self.r.sd_dir)
        self.assertFalse(self.r.holds(self.usb / "Music"))
        self.assertFalse(self.r.holds(self.usb / ".." / "state"))
        self.assertFalse(self.r.holds(self.usb))

    def test_own_music_is_not_a_recording(self) -> None:
        d = self.r.ready_dir()
        (d / "song.mp3").write_bytes(b"x")
        (d / "show.mp3").write_bytes(b"x")
        (d / "show.mp3.json").write_text("{}")
        old = self.usb / rec.USB_DIRNAME
        old.mkdir()
        (old / "before.mp3").write_bytes(b"x")
        self.assertEqual({i["name"] for i in self.r.list()}, {"show", "before"})
        with self.assertRaises(KeyError):
            self.r.delete(self.r._id(d / "song.mp3"))

    def active(self, minutes: int = 60) -> Path:
        part = self.r.ready_dir() / "show.mp3.part"
        part.write_bytes(b"sound")
        self.r._active = {"label": "Show", "path": str(part)[:-5], "part": str(part), "source_path": "http://x", "source": "stream",
                          "format": "mp3", "quality": "", "started_at": time.time() - 600,
                          "begun": time.monotonic() - 600, "gaps": False, "max_minutes": minutes}
        self.r._proc = mock.Mock()
        self.r._proc.poll.return_value = None
        self.player.mpv.get_property_safe.side_effect = lambda name, default=None: "http://x" if name == "path" else default
        self.r._set_claims([part])
        return part

    def test_pulled_while_recording(self) -> None:
        part = self.active()
        self.there = False
        goes_on = mock.Mock(side_effect=lambda left: self.r._set_claims([*self.r._claims(), self.r.sd_dir / "b.mp3.part"]))
        with mock.patch.object(rec.time, "sleep"), mock.patch.object(self.r, "start", goes_on), \
             mock.patch.object(rec, "LOG", self.dir / "log"), mock.patch.object(rec, "FIFO", self.dir / "fifo"):
            self.r._monitor()
        goes_on.assert_called_once_with(50)  # what is left of the hour
        self.assertIsNone(self.r._active)
        self.assertIn(part, self.r._claims())
        self.assertEqual(self.r.recover_partials(), 0)  # still away
        self.there = True
        self.assertEqual([i["name"] for i in self.r.list()], ["show"])
        self.assertNotIn(part, self.r._claims())

    def test_written_out_while_recording(self) -> None:
        """Real test on a board: 19 s in the Pi's memory were lost with the stick."""
        part = self.active()
        clock, looks = [0.0], []

        def sleep(seconds):
            clock[0] += seconds
            looks.append(1)
            if len(looks) == 10:
                self.r._active = None

        for where, wanted in ((part, 4), (self.r.ready_dir("sd") / "x.mp3.part", 0)):
            self.active()
            self.r._active["part"] = str(where)
            looks.clear()
            with mock.patch.object(rec, "settle") as settle, mock.patch.object(rec.time, "sleep", sleep), \
                 mock.patch.object(rec.time, "monotonic", lambda: clock[0]):
                self.r._monitor()
            self.assertEqual(settle.call_args_list, [mock.call(where)] * wanted)

    def test_leftover_of_a_trial(self) -> None:
        d = self.r.ready_dir()
        (d / ".safydo-1-2").write_bytes(b"1")
        (d / ".safydo-notes-x").write_bytes(b"1")
        self.r.ready_dir()
        self.assertEqual([f.name for f in d.iterdir()], [".safydo-notes-x"])

    def test_each_recording_has_its_own_name_in_mpv(self) -> None:
        """Real test on a board: cleared and set to the same name again at once,
        mpv kept writing into the closed recording and the next one stayed empty."""
        self.player.mpv.status.return_value = {"running": True, "idle": False, "path": "http://x"}
        self.player._on_radio_fifo.return_value = False
        self.player.saved_state.return_value = {"source": "stream"}
        with mock.patch.object(rec.subprocess, "Popen"), mock.patch.object(rec.shutil, "which", return_value="ffmpeg"), \
             mock.patch.object(rec.threading, "Thread"), mock.patch.object(self.r, "_label", return_value="Show"), \
             mock.patch.object(rec, "LOG", self.dir / "log"), mock.patch.object(rec, "FIFO", self.dir / "record.mka"):
            unfinished = self.active()  # from a drive that was away a moment ago
            unfinished.write_bytes(b"first")
            self.r._active = None
            with mock.patch.object(rec, "_safe_name", return_value="Show"), mock.patch.object(rec, "datetime") as now:
                now.now.return_value.__format__ = lambda s, f: "2026"
                (unfinished.parent / "2026 Show.mp3.part").write_bytes(b"first")
                for _ in range(2):
                    self.r.start()
                    self.r.stop()
            self.assertEqual((unfinished.parent / "2026 Show.mp3.part").read_bytes(), b"first")
            self.assertEqual(rec._fifos(), [])
        names = [c.args[1] for c in self.player.mpv.set_property.call_args_list if c.args[1]]
        self.assertEqual(len(set(names)), 2)
        self.assertTrue(all(n.endswith(".mka") for n in names))

    def test_encoder_died_first(self) -> None:
        """The writes fail before the drive's folder is gone."""
        self.active()
        self.r._proc.poll.return_value = 1
        with mock.patch.object(rec.time, "sleep"), mock.patch.object(self.r, "start") as goes_on, \
             mock.patch.object(rec.os, "fsync", side_effect=OSError(5, "I/O error")), \
             mock.patch.object(rec, "LOG", self.dir / "log"), mock.patch.object(rec, "FIFO", self.dir / "fifo"):
            self.r._monitor()
        goes_on.assert_called_once()

    def test_encoder_died_drive_fine(self) -> None:
        self.active()
        self.r._proc.poll.return_value = 1
        with mock.patch.object(rec.time, "sleep"), mock.patch.object(self.r, "start") as goes_on, \
             mock.patch.object(rec, "LOG", self.dir / "log"), mock.patch.object(rec, "FIFO", self.dir / "fifo"):
            self.r._monitor()
        goes_on.assert_not_called()
        self.assertEqual([i["name"] for i in self.r.list()], ["show"])

    def test_another_stick_does_not_lose_it(self) -> None:
        part = self.active()
        self.r._active = None
        self.usb.rename(self.dir / "stick A")
        self.r.ready_dir()  # stick B, the same folder on it
        self.assertEqual(self.r.recover_partials(), 0)
        self.assertEqual(self.r._claims(), [part])
        rec.shutil.rmtree(self.usb)
        (self.dir / "stick A").rename(self.usb)
        self.assertEqual(self.r.recover_partials(), 1)
        self.assertEqual(self.r._claims(), [])

    def test_a_lost_part_is_forgotten_in_the_end(self) -> None:
        part = self.active()
        self.r._active = None
        part.unlink()
        self.r.recover_partials()
        self.assertEqual(self.r._claims(), [part])
        with mock.patch.object(rec.time, "time", return_value=time.time() + rec.ORPHAN_S + 5):
            self.r.recover_partials()
        self.assertEqual(self.r._claims(), [])

    def watch(self, paused: bool, seconds: float, wall_jump: float = 0) -> str | None:
        """_monitor for so long, with a file that doesn't grow. Why it ended."""
        self.active(minutes=60)
        why, clock = [], [time.monotonic()]
        self.r._active["begun"] = clock[0]
        end = clock[0] + seconds
        answers = {"path": "http://x", "pause": paused}
        self.player.mpv.get_property_safe.side_effect = lambda name, default=None: answers.get(name, default)

        def sleep(s):
            clock[0] += s
            if clock[0] > end:
                self.r._active = None

        def stop(reason):
            why.append(reason)
            self.r._active = None

        real = time.time()
        with mock.patch.object(rec.time, "sleep", sleep), mock.patch.object(rec.time, "monotonic", lambda: clock[0]), \
             mock.patch.object(rec.time, "time", lambda: real + wall_jump), mock.patch.object(self.r, "stop", stop):
            self.r._monitor()
        return why[0] if why else None

    def test_a_long_pause_ends_it(self) -> None:
        self.assertIsNone(self.watch(paused=True, seconds=8))
        self.assertEqual(self.watch(paused=True, seconds=60), "playback was paused")
        self.assertIsNone(self.watch(paused=False, seconds=60))  # the station went quiet: it may come back

    def test_the_clock_jumps(self) -> None:
        self.assertIsNone(self.watch(paused=False, seconds=60, wall_jump=9 * 3600))

    def test_stop_does_not_wait_for_a_quiet_station(self) -> None:
        self.active()
        self.r._active["gaps"] = True
        self.r._proc = rec.subprocess.Popen(["bash", "-c", "trap '' TERM; while :; do sleep 0.1; done"])
        begun = time.monotonic()
        with mock.patch.object(rec, "LOG", self.dir / "log"), mock.patch.object(rec, "FIFO", self.dir / "fifo"), \
             mock.patch.object(rec, "file_length", lambda f, t: 42.0):
            self.r.stop()
        self.assertLess(time.monotonic() - begun, 8)
        self.assertEqual([i["duration"] for i in self.r.list()], [42.0])  # not the time on the clock

    def test_claim_of_an_older_version(self) -> None:
        d = self.r.ready_dir("sd")
        (d / "a.mp3.part").write_bytes(b"x")
        (d / "a.mp3").write_bytes(b"other")
        self.r._claim.write_text(json.dumps({"part": str(d / "a.mp3.part")}))
        self.assertEqual(self.r.recover_partials(), 1)
        self.assertEqual({i["name"] for i in self.r.list()}, {"a", "a (2)"})  # neither is lost
        self.assertFalse(self.r._claim.exists())


@unittest.skipUnless(shutil.which("mpv") and shutil.which("ffmpeg"), "needs mpv and ffmpeg")
class RealStations(unittest.TestCase):
    """What stations really send, through a real mpv into a file."""

    def record(self, codec: list[str], mime: str, fmt: str) -> dict:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        d = Path(tmp.name)
        data = subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=r=44100:d=40", "-ac", "2", *codec, "-"],
                              capture_output=True, check=True).stdout
        step = len(data) // 400  # a tenth of a second

        class Station(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a) -> None:
                pass

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", mime)
                self.end_headers()
                try:
                    for at in range(0, len(data), step):
                        self.wfile.write(data[at:at + step])
                        time.sleep(0.1)
                except OSError:
                    pass

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Station)
        srv.daemon_threads = True
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        proc = subprocess.Popen(["mpv", "--no-config", "--no-video", "--idle=yes", "--keep-open=yes", "--ao=null", "--cache=yes",
                                 f"--input-ipc-server={d / 'sock'}", "--really-quiet"])
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        mpv = MpvClient(d / "sock")
        self.assertTrue(mpv.wait_available(10))
        player = mock.Mock(mpv=mpv)
        player._on_radio_fifo.return_value, player._is_live.return_value = False, True
        player.saved_state.return_value = {"source": "stream", "meta": {"name": "S"}}
        r = rec.Recorder(player, d, {"recording.location": "sd", "recording.format": fmt}.get)
        with mock.patch.object(rec, "FIFO", d / "record.mka"), mock.patch.object(rec, "LOG", d / "log"):
            mpv.loadfile(f"http://127.0.0.1:{srv.server_port}/live")
            time.sleep(2.5)
            r.start()
            time.sleep(4)
            r.stop()
        got = r.list()
        self.assertEqual(len(got), 1, r.status())
        about = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name:format=duration", "-of", "json",
                                           str(r.resolve(got[0]["id"]))], capture_output=True, check=True).stdout)
        return {"codec": about["streams"][0]["codec_name"], "seconds": float(about["format"].get("duration") or 4)}

    def test_aac(self) -> None:
        for fmt, codec in (("original", "aac"), ("mp3", "mp3")):
            got = self.record(["-c:a", "aac", "-f", "adts"], "audio/aac", fmt)
            self.assertEqual(got["codec"], codec)
            self.assertAlmostEqual(got["seconds"], 4, delta=1.5)

    def test_mp3_and_opus(self) -> None:
        self.assertEqual(self.record(["-c:a", "libmp3lame", "-f", "mp3"], "audio/mpeg", "original")["codec"], "mp3")
        self.assertEqual(self.record(["-c:a", "libopus", "-f", "ogg"], "audio/ogg", "original")["codec"], "opus")


if __name__ == "__main__":
    unittest.main()
