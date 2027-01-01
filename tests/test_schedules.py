"""Scheduled recordings: the calendar on a clock turned by hand, the parts with
a real ffmpeg, and who gets the one FM tuner.

Run from the repo root: python3 -m unittest tests.test_schedules
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend.services import guard_proxy
from backend.services import radio as radio_mod
from backend.services import schedules as sc
from backend.services import stream_info
from backend.services.recorder import Recorder

RO = ZoneInfo("Europe/Bucharest")
TONE = ["-re", "-f", "lavfi", "-i", "anoisesrc=r=44100:a=0.1"]


def at(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=RO).timestamp()


def show(**kw) -> dict:
    return {"time": "20:00", "days": [], "date": "2026-12-24", "minutes": 120,
            "source": {"type": "station", "id": "one", "name": "One"}, **kw}


class FakePlayer:
    def __init__(self, state: Path, fmt: str) -> None:
        cfg = {"recording.format": fmt, "recording.location": "sd", "paths.usb_mount": str(state / "usb")}
        self.recorder = Recorder(self, state, cfg.get)
        self.links = None
        self.cfg = cfg

    def get_stream(self, stream_id):
        return {"id": "one", "url": "http://radio.example/live"} if stream_id == "one" else None


class Base(unittest.TestCase):
    fmt = "mp3"

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now = at("2026-12-23T12:00")
        self.radio = mock.Mock()
        self.ready = True
        # Needs root; class Isolated tests it on a board.
        for p in (mock.patch.object(sc, "zone_name", lambda: "Europe/Bucharest"),
                  mock.patch.object(guard_proxy, "own_network", lambda: None)):
            p.start()
            self.addCleanup(p.stop)
        self.s = self.make()

    def make(self, real_clock=False):
        player = FakePlayer(self.dir, self.fmt)
        self.player = player
        return sc.Schedules(player, self.radio, self.dir, player.cfg.get, wall=time.time if real_clock else lambda: self.now,
                            ready=lambda: self.ready, run_dir=self.dir)


class Calendar(Base):
    def setUp(self) -> None:
        super().setUp()
        self.begun = []
        self.s._launch = lambda run: (self.begun.append(run), self.s._live.setdefault(run["id"], {
            "stop": sc._Stop(), "phase": "x", "error": None, "bytes": 0, "thread": None}))

    def tick(self, text: str) -> None:
        self.now = at(text)
        self.s.tick()

    def end_all(self) -> None:
        self.s._live.clear()
        self.s._runs.clear()

    def test_once_on_its_day(self) -> None:
        self.s.save(show())
        self.tick("2026-12-23T20:00:30")
        self.assertEqual(self.begun, [])
        self.assertEqual(self.s.status()["next"]["at"], at("2026-12-24T20:00"))
        self.tick("2026-12-24T20:00:01")
        self.assertEqual(self.begun[0]["until"], at("2026-12-24T22:00"))
        self.tick("2026-12-24T20:00:03")
        self.assertEqual(len(self.begun), 1)
        self.assertFalse(self.s.list()[0]["enabled"])

    def test_every_week_past_midnight(self) -> None:
        self.s.save(show(days=[2], date=None, time="23:30", minutes=90))  # 23 Dec 2026 is a Wednesday
        self.tick("2026-12-23T23:30:01")
        self.end_all()
        self.tick("2026-12-24T00:30")  # stopped by hand: not again
        self.assertEqual(len(self.begun), 1)
        self.tick("2026-12-30T23:30:01")
        self.assertEqual(len(self.begun), 2)

    def test_box_comes_on_in_the_middle(self) -> None:
        self.s.save(show())
        self.tick("2026-12-24T21:15")
        self.assertEqual(self.begun[0]["until"], at("2026-12-24T22:00"))
        self.assertEqual(self.begun[0]["planned"], 45 * 60)

    def test_missed_says_so(self) -> None:
        self.s.save(show())
        self.tick("2026-12-25T09:00")
        self.assertEqual(self.begun, [])
        x = self.s.list()[0]
        self.assertFalse(x["last"]["ok"])
        self.assertFalse(x["enabled"])

    def test_running_show_starts_now_but_a_past_one_is_refused(self) -> None:
        self.now = at("2026-12-24T20:30")
        self.s.save(show())
        self.s.tick()
        self.assertEqual(len(self.begun), 1)
        with self.assertRaises(ValueError):
            self.s.save(show(date="2026-12-22"))
        # Weekly, set after today's: that one isn't "missed".
        self.now = at("2026-12-24T23:00")
        new = self.s.save(show(days=[3], date=None))
        self.s.tick()
        self.assertIsNone(next(x for x in self.s.list() if x["id"] == new["id"])["last"])

    def test_set_again_after_a_stop(self) -> None:
        item = self.s.save(show())
        self.tick("2026-12-24T20:00:01")
        self.end_all()
        self.tick("2026-12-24T20:05")
        self.assertEqual(len(self.begun), 1)
        self.s.save(show(minutes=180), item["id"])
        self.tick("2026-12-24T20:06")
        self.assertEqual(self.begun[1]["until"], at("2026-12-24T23:00"))

    def test_waits_for_the_clock(self) -> None:
        self.s.save(show())
        self.ready = False
        self.tick("2026-12-24T20:00:01")
        self.assertEqual(self.begun, [])

    def test_three_at_once(self) -> None:
        for _ in range(4):
            self.s.save(show())
        self.tick("2026-12-24T20:00:01")
        self.assertEqual(len(self.begun), 3)
        self.end_all()
        self.tick("2026-12-24T20:10")
        self.assertEqual(len(self.begun), 4)

    def test_bad_input(self) -> None:
        for bad in ({"time": "8pm"}, {"date": None}, {"minutes": 0}, {"minutes": 721}, {"days": [7]},
                    {"source": {"type": "file", "id": "/x"}}, {"source": {"type": "radio", "frequency_khz": 5}}):
            with self.subTest(bad), self.assertRaises(ValueError):
                self.s.save(show(**bad))

    def test_shutdown_waits(self) -> None:
        done = []
        self.s.save(show())
        self.tick("2026-12-24T20:00:01")
        self.s.when_done(lambda: done.append(1))
        self.tick("2026-12-24T20:00:05")
        self.assertEqual(done, [])
        self.end_all()
        self.tick("2026-12-24T22:00:05")
        self.tick("2026-12-24T22:00:07")
        self.assertEqual(done, [1])

    def test_station_got_another_id(self) -> None:
        self.s.save(show())
        self.tick("2026-12-24T20:00:01")
        self.s.rename_stations({"one": "two", "two": "three"})
        self.assertEqual((self.s.list()[0]["source"]["id"], self.s._runs[0]["source"]["id"]), ("two", "two"))

    def test_survives_a_restart(self) -> None:
        self.s.save(show(name="Show"))
        self.assertEqual([x["name"] for x in self.make().list()], ["Show"])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Parts(Base):
    def setUp(self) -> None:
        super().setUp()
        self.s = self.make(real_clock=True)
        self.addCleanup(lambda: self.s.stop())
        p = mock.patch.object(sc, "BACKOFF_S", (0.2,))
        p.start()
        self.addCleanup(p.stop)
        self.s._input = lambda source: (list(TONE), True)

    def begin(self, seconds: float, source=None) -> dict:
        item = self.s.save(show(date="2099-01-01"))
        with self.s._lock:
            item["source"] = source or item["source"]
            self.s._begin(item, time.time(), time.time() + seconds)
        return item

    def wait(self, cond, timeout=20.0) -> None:
        end = time.monotonic() + timeout
        while not cond():
            self.assertLess(time.monotonic(), end, "took too long")
            time.sleep(0.05)

    def test_whole_show(self) -> None:
        item = self.begin(4)
        self.wait(lambda: not self.s.running())
        recs = self.player.recorder.list()
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["label"], "One")
        self.assertAlmostEqual(recs[0]["duration"], 4, delta=1.6)
        last = self.s.list()[0]["last"]
        self.assertTrue(last["ok"])
        self.assertEqual(last["planned"], 4)
        self.assertEqual(json.loads(self.s.runs_file.read_text())["runs"], [])
        self.assertEqual([p.name for p in self.dir.glob("recordings/*.part")], [])
        self.assertTrue(item["id"])

    def test_a_drop_is_joined(self) -> None:
        inputs = [["-f", "lavfi", "-i", "anoisesrc=r=44100:a=0.1:d=2"], list(TONE)]
        self.s._input = lambda source: (inputs.pop(0) if len(inputs) > 1 else inputs[0], True)
        self.begin(5)
        self.wait(lambda: not self.s.running())
        self.assertEqual(len(self.player.recorder.list()), 1)
        left = sorted(p.name for p in (self.dir / "recordings").iterdir())
        self.assertEqual(len(left), 2, left)  # the file and its sidecar
        said = self.player.recorder.list()[0]["duration"]
        audio = next(p for p in (self.dir / "recordings").iterdir() if p.suffix != ".json")
        raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(audio), "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                             capture_output=True, check=True).stdout
        self.assertAlmostEqual(said, len(raw) / 16000, delta=0.3)
        self.assertGreater(said, 3)

    def test_goes_on_after_a_restart(self) -> None:
        self.begin(9)
        self.wait(lambda: self.s.status()["running"][0]["bytes"] > 0)
        self.s.stop()
        run = json.loads(self.s.runs_file.read_text())["runs"][0]
        self.assertEqual(len(run["parts"]), 1)
        self.s = self.make(real_clock=True)
        self.s._input = lambda source: (list(TONE), True)
        self.s.tick()
        self.wait(lambda: not self.s.running())
        self.assertEqual(len(self.player.recorder.list()), 1)
        self.assertGreater(self.player.recorder.list()[0]["duration"], 4)

    def test_stop_keeps_the_file(self) -> None:
        item = self.begin(60)
        self.wait(lambda: self.s.status()["running"][0]["bytes"] > 0)
        self.assertTrue(self.s.stop_recording(item["id"]))
        self.wait(lambda: not self.s.running())
        self.assertEqual(self.s.list()[0]["last"]["reason"], "stopped")
        self.assertEqual(len(self.player.recorder.list()), 1)
        self.s.tick()
        self.assertFalse(self.s.running())

    def test_saving_fails_once(self) -> None:
        real = self.s._join
        self.s._join = mock.Mock(side_effect=OSError("No space left on device"))
        self.begin(3)
        self.wait(lambda: not self.s.running())
        last = self.s.list()[0]["last"]
        self.assertFalse(last["ok"])
        self.assertIn("tried again", last["error"])
        self.s.tick()
        self.assertFalse(self.s.running())  # in a minute, not at once
        self.s._join = real
        with self.s._lock:
            self.s._runs[0]["save_at"] = 0
        self.s.tick()
        self.wait(lambda: not self.s.running())
        self.assertTrue(self.s.list()[0]["last"]["ok"])
        self.assertEqual(len(self.player.recorder.list()), 1)
        self.assertEqual(self.s._runs, [])

    def test_nothing_comes(self) -> None:
        def no(source):
            raise ValueError("The station didn't answer")

        self.s._input = no
        self.begin(1.5)
        self.wait(lambda: not self.s.running())
        last = self.s.list()[0]["last"]
        self.assertFalse(last["ok"])
        self.assertEqual(last["error"], "The station didn't answer")
        self.assertEqual(self.player.recorder.list(), [])

    def test_ffmpeg_reason_has_no_address(self) -> None:
        self.s._input = lambda source: (["-i", "http://127.0.0.1:9/secret?sig=1"], True)
        self.begin(1.5)
        self.wait(lambda: not self.s.running())
        self.assertNotIn("sig", self.s.list()[0]["last"]["error"])

    def test_drive_pulled(self) -> None:
        usb = self.dir / "usb"
        usb.mkdir()
        drive = usb / "SAFYDO Recordings"
        self.player.cfg["recording.location"] = "auto"
        there = [True]
        self.player.recorder.usb_mount = lambda: usb if there[0] else None
        self.begin(6)
        self.wait(lambda: self.s.status()["running"][0]["bytes"] > 0)
        there[0] = False
        drive.rename(self.dir / "gone")
        with mock.patch.object(sc.shutil, "disk_usage", side_effect=lambda p, real=shutil.disk_usage: real(p)):
            self.wait(lambda: not self.s.running())
        self.assertEqual({r["location"] for r in self.player.recorder.list()}, {"sd"})
        (self.dir / "gone").rename(drive)
        there[0] = True
        self.s.tick()
        self.wait(lambda: not self.s.running())
        self.assertEqual({r["location"] for r in self.player.recorder.list()}, {"sd", "usb"})
        self.assertEqual(json.loads(self.s.runs_file.read_text())["runs"], [])

    def usb(self) -> Path:
        usb = self.dir / "usb"
        usb.mkdir()
        self.player.cfg["recording.location"] = "auto"
        self.player.recorder.usb_mount = lambda: usb if usb.exists() else None
        return usb

    def test_drive_turns_read_only(self) -> None:
        self.usb()
        self.begin(7)
        self.wait(lambda: self.s.status()["running"][0]["bytes"] > 0)
        first = Path(self.s._runs[0]["parts"][0]["path"])
        real_replace, real_open, faulty = os.replace, os.open, [True]

        def replace(a, b):
            if faulty[0] and "usb" in Path(a).parts:
                raise OSError(30, "Read-only file system")
            return real_replace(a, b)

        def opened(path, *a, **kw):
            if faulty[0] and "usb" in Path(str(path)).parts:
                raise OSError(30, "Read-only file system")
            return real_open(path, *a, **kw)

        with mock.patch.object(os, "replace", replace), mock.patch.object(os, "open", opened):
            subprocess.run(["pkill", "-TERM", "-f", str(first)], check=False)  # as ffmpeg ends on a write error
            self.wait(lambda: not self.s.running())
            self.assertEqual([r["location"] for r in self.player.recorder.list()], ["sd"])  # the rest of the show
            self.assertTrue(first.exists())
            self.assertGreater(self.s._runs[0]["save_at"], time.time() + 60)  # not tried every 2 s
            self.s.tick()
            self.assertFalse(self.s.running())
        faulty[0] = False
        self.s._runs[0]["save_at"] = 0
        self.s.tick()
        self.wait(lambda: not self.s.running())
        self.assertEqual({r["location"] for r in self.player.recorder.list()}, {"sd", "usb"})
        self.assertEqual(self.s._runs, [])

    def test_another_stick_does_not_lose_it(self) -> None:
        usb = self.usb()
        self.begin(5)
        self.wait(lambda: self.s.status()["running"][0]["bytes"] > 0)
        usb.rename(self.dir / "stick A")
        self.wait(lambda: not self.s.running())
        (usb / "SAFYDO Recordings").mkdir(parents=True)  # stick B
        self.s.tick()
        self.assertFalse(self.s.running())
        self.assertEqual(len(self.s._runs), 1)
        shutil.rmtree(usb)
        (self.dir / "stick A").rename(usb)
        self.s.tick()
        self.wait(lambda: not self.s.running())
        self.assertIn("usb", {r["location"] for r in self.player.recorder.list()})
        self.assertEqual(self.s._runs, [])

    def test_fm_opens_and_closes_the_tuner(self) -> None:
        self.radio.record_open.side_effect = lambda khz, begin: begin()
        self.radio.record_close.side_effect = lambda end: end()
        self.begin(3, {"type": "radio", "frequency_khz": 93500, "name": "RFI"})
        self.wait(lambda: not self.s.running())
        self.radio.record_open.assert_called_once()
        self.radio.record_close.assert_called_once()
        self.assertEqual(len(self.player.recorder.list()), 1)


class PartsOriginal(Parts):
    fmt = "original"

    def begin(self, seconds, source=None):
        # -c copy has nothing to copy from a tone generator.
        with mock.patch.object(self.player.recorder, "settings", lambda: {
                **Recorder(self.player, self.dir, self.player.cfg.get).settings(), "format": "flac"}):
            return super().begin(seconds, source)


class FakeTuner:
    id, label, card, capture_unit = "dabboard", "D", "dabboard", "unit"
    pcm_format, clocks_first, hardware_seek, multipath_max = "s16le", False, False, 255

    def __init__(self) -> None:
        self.up, self.khz, self.log = False, 0, []

    def tools_present(self):
        return True

    system_ready = tools_present

    def running(self):
        return self.up

    def boot(self, khz):
        self.up, self.khz = True, khz
        self.log.append("boot")

    def tune(self, khz):
        self.khz = khz
        self.log.append(f"tune {khz}")
        return True

    def shutdown(self):
        self.up = False
        self.log.append("reset")
        return True

    def clocks_stopping(self):
        self.log.append("clocks off")

    def clocks_started(self):
        self.log.append("clocks on")

    def signal(self):
        return {}


class OneTuner(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        cfg = {"radio.enabled": "true", "radio.board": "dabboard", "radio.last_frequency_khz": "93500"}
        player = mock.Mock(muted=False)
        self.r = radio_mod.RadioService(player, Path(tmp.name), Path(tmp.name), cfg.get, cfg.__setitem__)
        self.t = self.r._tuner = FakeTuner()
        for name, value in (("board_supported", lambda: True), ("_undervoltage_now", lambda: False),
                            ("_systemctl", lambda *a: self.t.log.append(a[0]))):
            p = mock.patch.object(radio_mod.RadioService, name, staticmethod(value))
            p.start()
            self.addCleanup(p.stop)
        p = mock.patch("backend.services.audio_verify.ensure_playback_ready", lambda *a: None)
        p.start()
        self.addCleanup(p.stop)
        self.began = mock.Mock()

    def test_nobody_listening(self) -> None:
        self.r.record_open(93500, self.began)
        self.assertTrue(self.t.up)
        self.assertFalse(self.r.listening)
        self.r.release()  # a station starts
        self.assertTrue(self.t.up)
        self.r.record_close(lambda: None)
        self.assertFalse(self.t.up)

    def test_listener_joins_and_leaves(self) -> None:
        self.r.record_open(93500, self.began)
        self.r.play()
        self.assertEqual(self.r.frequency_khz, 93500)
        self.assertNotIn("tune 93500", self.t.log)  # the recording isn't disturbed
        self.r.release()
        self.assertTrue(self.t.up)
        self.assertNotIn("clocks off", self.t.log)
        self.r.record_close(lambda: None)
        self.assertFalse(self.t.up)

    def test_listener_stays_after_it(self) -> None:
        self.r.play(93500)
        self.r.record_open(93500, self.began)
        self.r.record_close(lambda: None)
        self.assertTrue(self.t.up)
        self.assertTrue(self.r.listening)

    def test_listener_elsewhere_moves_along(self) -> None:
        self.r.play(107900)
        self.r.record_open(93500, self.began)
        self.assertEqual((self.t.khz, self.r.frequency_khz), (93500, 93500))
        for call in (lambda: self.r.tune(107900), lambda: self.r.play(107900), self.r.seek, self.r.start_scan,
                     lambda: self.r.set_enabled(False), lambda: self.r.record_open(107900, self.began)):
            with self.assertRaises(ValueError):
                call()
        self.assertEqual(self.r.recording_khz, 93500)

    def test_two_shows_share_a_frequency(self) -> None:
        self.r.record_open(93500, self.began)
        self.r.record_open(93500, self.began)
        self.assertEqual(self.t.log.count("tune 93500"), 0)
        self.r.record_close(lambda: None)
        self.assertTrue(self.t.up)
        self.r.record_close(lambda: None)
        self.assertFalse(self.t.up)

    def test_a_running_scan_gives_way(self) -> None:
        self.r.play(93500)
        real = self.t.tune
        self.t.tune = lambda khz: (time.sleep(0.01), real(khz))[1]
        self.r.start_scan()
        time.sleep(0.1)
        self.r.record_open(101500, self.began)
        self.assertFalse(self.r.scan["running"])
        self.assertEqual(self.t.khz, 101500)

    def test_failed_start_lets_go(self) -> None:
        self.t.boot = mock.Mock(side_effect=OSError("no"))
        with self.assertRaises(OSError):
            self.r.record_open(93500, self.began)
        self.assertEqual(self.r.recording_khz, 0)
        self.assertFalse(self.t.up)

    def test_clock_master_order(self) -> None:
        self.t.clocks_first = True
        with mock.patch.object(self.r, "_wait_clocks", lambda: self.t.log.append("clocks run")):
            self.r.record_open(93500, lambda: self.t.log.append("capture"))
            self.assertEqual(self.t.log, ["capture", "clocks run", "boot"])
            self.t.log.clear()
            self.r.record_close(lambda: self.t.log.append("capture ends"))
        self.assertEqual(self.t.log, ["clocks off", "capture ends", "reset"])


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class Guard(unittest.TestCase):
    """A station's server sends ffmpeg to an address it may not reach."""

    def setUp(self) -> None:
        import http.server

        hits = self.hits = []

        class Web(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                hits.append((self.headers["Host"], self.path))
                port = self.server.server_address[1]
                if self.path == "/away":
                    self.send_response(302)
                    self.send_header("Location", f"http://secret.example:{port}/wav")
                    self.end_headers()
                    return
                self.send_response(200)
                self.end_headers()
                if self.path == "/list.m3u8":
                    self.wfile.write(f"#EXTM3U\n#EXT-X-TARGETDURATION:2\n#EXTINF:2,\nhttp://secret.example:{port}/a.ts\n"
                                     "#EXT-X-ENDLIST\n".encode())
                else:
                    self.wfile.write(b"RIFF\xff\xff\xff\x7fWAVEfmt \x10\0\0\0\x01\0\x01\0\x40\x1f\0\0\x80\x3e\0\0\x02\0\x10\0"
                                     b"data\xff\xff\xff\x7f" + b"\1\2" * 8000)

            def log_message(self, *a):
                pass

        self.web = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Web)
        threading.Thread(target=self.web.serve_forever, daemon=True).start()
        self.addCleanup(self.web.server_close)
        self.addCleanup(self.web.shutdown)
        real = guard_proxy.socket.getaddrinfo
        names = {"radio.example": "127.0.0.1", "secret.example": "127.0.0.2"}
        for p in (mock.patch.object(guard_proxy.socket, "getaddrinfo", lambda h, *a, **k: real(names.get(h, h), *a, **k)),
                  mock.patch.object(guard_proxy.lookup, "address_allowed", lambda a, public: a == "127.0.0.1")):
            p.start()
            self.addCleanup(p.stop)
        self.proxy = guard_proxy.GuardProxy(True)
        self.proxy.serve()
        self.addCleanup(self.proxy.close)

    def read(self, path: str) -> int:
        url = f"http://radio.example:{self.web.server_address[1]}{path}"
        return len(subprocess.run(
            ["ffmpeg", "-v", "error", "-nostdin", "-http_proxy", self.proxy.url, "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto",
             "-i", url, "-f", "s16le", "-"], capture_output=True, timeout=30, check=False).stdout)

    def test_allowed(self) -> None:
        self.assertGreater(self.read("/wav"), 15000)

    def test_redirect_and_segment_refused(self) -> None:
        for path in ("/away", "/list.m3u8"):
            self.assertEqual(self.read(path), 0)
        self.assertEqual({h.split(":")[0] for h, _ in self.hits}, {"radio.example"})


    @unittest.skipUnless(os.geteuid() == 0, "needs root")
    def test_isolated(self) -> None:
        """httpproxy:// (or anything) straight to an address: there is no network."""
        port, done = self.web.server_address[1], []

        def start(via: str) -> None:
            for args in (["-http_proxy", via, "-i", f"http://radio.example:{port}/wav"],
                         ["-i", f"http://127.0.0.1:{port}/wav"], ["-i", f"httpproxy://127.0.0.1:{port}/x:80"]):
                done.append(subprocess.Popen(
                    ["ffmpeg", "-v", "error", "-nostdin", "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto", *args,
                     "-f", "s16le", "-"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL))

        proxy = guard_proxy.start_behind_proxy(True, start)
        self.addCleanup(proxy.close)
        got = [len(p.communicate(timeout=30)[0]) for p in done]
        self.assertGreater(got[0], 15000)
        self.assertEqual(got[1:], [0, 0])
        self.assertEqual(len(self.hits), 1)


class LanTrust(unittest.TestCase):
    def test_public_once_is_public_for_good(self) -> None:
        for lan, public in (({"nas.lan"}, False), (set(), True)):
            with mock.patch.object(stream_info, "_grab", lambda url, *a, **k: stream_info._Chunk(url, "", b"\xff\xfbx", None)), \
                    mock.patch.object(stream_info.lookup, "host_is_lan", lambda u, lan=lan: u.split("/")[2] in lan):
                self.assertEqual(stream_info.record_address("http://nas.lan/x", "a")[2], public)


    def test_lan_master_with_a_public_variant(self) -> None:
        master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\nhttp://cdn.example/v.m3u8\n"
        with mock.patch.object(stream_info, "_grab", lambda url, *a, **k: stream_info._Chunk(url, "", master, None)), \
                mock.patch.object(stream_info.lookup, "host_allowed", lambda u, p: True), \
                mock.patch.object(stream_info.lookup, "host_is_lan", lambda u: "nas.lan" in u):
            self.assertEqual(stream_info.record_address("http://nas.lan/m", "a"), ("http://cdn.example/v.m3u8", True, True))

    def test_the_proxy_closes_the_lan_after_a_public_hop(self) -> None:
        proxy = guard_proxy.GuardProxy(False)
        self.addCleanup(proxy.server_close)
        with mock.patch.object(guard_proxy.lookup, "_is_own_address", lambda a: False):
            self.assertTrue(proxy.allows(["192.168.2.50"]))
            self.assertFalse(proxy.allows(["127.0.0.1"]))
            self.assertTrue(proxy.allows(["192.168.2.50"]))
            self.assertTrue(proxy.allows(["1.1.1.1"]))
            self.assertFalse(proxy.allows(["192.168.2.50"]))
        self.assertTrue(proxy.public_only)


class Address(unittest.TestCase):
    def test_playlists_and_variants(self) -> None:
        pages = {
            "http://a.example/x.pls": b"[playlist]\nFile1=http://b.example/live\n",
            "http://b.example/live": b"\xff\xfb\x90audio",
            "http://a.example/m.m3u8": b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000\nlow.m3u8\n"
                                       b"#EXT-X-STREAM-INF:BANDWIDTH=256000\nhigh.m3u8\n",
            "http://a.example/page": b"<html></html>",
        }
        grab = lambda url, public, *a, **k: stream_info._Chunk(url, "", pages[url], None) if url in pages else None  # noqa: E731
        with mock.patch.object(stream_info, "_grab", grab), \
                mock.patch.object(stream_info.lookup, "host_is_lan", lambda u: False), \
                mock.patch.object(stream_info.lookup, "host_allowed", lambda u, p: True):
            get = lambda u: stream_info.record_address(u, "libmpv")  # noqa: E731
            self.assertEqual(get("http://a.example/x.pls"), ("http://b.example/live", False, True))
            self.assertEqual(get("http://a.example/m.m3u8"), ("http://a.example/high.m3u8", True, True))
            self.assertIsNone(get("http://a.example/page"))
            self.assertIsNone(get("http://gone.example/"))


if __name__ == "__main__":
    unittest.main()
