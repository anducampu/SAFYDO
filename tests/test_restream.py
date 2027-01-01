"""The stream Safydo sends out: settings, what plays, the engine with a real ffmpeg."""

import errno
import json
import os
import shutil
import socket
import subprocess
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from backend.services import restream, restream_engine as eng

HAVE = shutil.which("ffmpeg") and shutil.which("ffprobe")


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def source(path, seq=1, **kw) -> dict:
    return {"path": str(path), "kind": "file", "live": False, "paused": False, "filters": [], "start": 0.0, "codec": "", "rate": 44100,
            "channels": 2, "title": "A song", "seq": seq, "follows": False, **kw}


class Settings(unittest.TestCase):
    def test_refused(self) -> None:
        for bad in ({"mount": "/a b"}, {"mount": "/admin/x"}, {"mount": "/../x"}, {"host": "http://x"}, {"host": "a\r\nb"}, {"port": 8000},
                    {"port": 80}, {"username": "a:b"}, {"name": "x\r\nIce: 1"}, {"format": "wma"}, {"enabled": "yes"}, {"nope": 1}):
            with self.assertRaises(ValueError, msg=bad):
                restream.validate(bad)
        self.assertEqual(restream.validate({"mount": "live.mp3"}), {"mount": "/live.mp3"})

    def test_bitrate_fits_the_codec(self) -> None:
        self.assertEqual(restream.bitrate_for("he-aac-v2", 192), 56)
        self.assertEqual(restream.bitrate_for("mp3", 0), 192)

    def test_link_address_inside_an_edl(self) -> None:
        url = "https://x.example/a;b,c?d=1"
        self.assertEqual(restream.edl_url(f"edl://!new_stream;!no_clip;!no_chapters;%{len(url)}%{url},length=9;%4%rest"), url)
        self.assertIsNone(restream.edl_url("edl://file.mkv"))

    def test_password_is_never_told(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cfg: dict = {}
            r = restream.Restream(mock.Mock(), None, Path(d), cfg.get, cfg.__setitem__, Path(d) / "run")
            with mock.patch.object(r, "_systemctl", return_value=True):
                r.update({"password": "hush", "host": "cast.example"})
                r.update({"enabled": True, "server": "external"})
            self.assertNotIn("hush", json.dumps([r.status(), cfg]))
            self.assertEqual(json.loads((Path(d) / "run/config.json").read_text())["password"], "hush")
            for elsewhere in ({"host": "other.example"}, {"host_port": 8001}, {"tls": "verify"}):
                with mock.patch.object(r, "_systemctl", return_value=True):
                    before = {k: r.settings()[k] for k in elsewhere}
                    self.assertFalse(r.update(elsewhere)["password_set"])
                    self.assertNotIn("hush", (Path(d) / "run/config.json").read_text())
                    self.assertTrue(r.update(before)["password_set"])
            self.assertEqual((Path(d) / "run/config.json").stat().st_mode & 0o777, 0o600)


class Services(unittest.TestCase):
    def test_icecast_runs_only_while_it_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as d, mock.patch.object(restream, "ICECAST", Path("/bin/sh")):
            cfg: dict = {}
            r = restream.Restream(mock.Mock(), None, Path(d), cfg.get, cfg.__setitem__, Path(d) / "run")
            running = set()

            def systemctl(verb: str, *units: str) -> bool:
                (running.difference_update if verb == "stop" else running.update)(units)
                return True

            with mock.patch.object(r, "_systemctl", side_effect=systemctl), mock.patch.object(r, "_write", side_effect=lambda p, t, g=None: p.write_text(t)):
                for patch, icecast in (({"server": "internal"}, False), ({"enabled": True}, True), ({"server": "direct"}, False),
                                       ({"server": "internal"}, True), ({"server": "external", "host": "x.example"}, False),
                                       ({"server": "internal"}, True), ({"enabled": False}, False)):
                    r.update(patch)
                    self.assertEqual(restream.ICECAST_UNIT in running, icecast, patch)


class WhatPlays(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.props = {"path": "/media/usb/a.mp3", "time-pos": 10.0, "audio-codec-name": "mp3", "media-title": "A",
                      "audio-params": {"samplerate": 44100, "channel-count": 2}}
        self.player = mock.Mock()
        self.player.mpv.get_property_safe.side_effect = lambda n, d=None: self.props.get(n, d)
        self.player.eq.pre_filters = []
        self.player._gains = {"loudness": -4.0}
        self.player.saved_state.return_value = {}
        self.player._is_live.return_value = True
        self.r = restream.Restream(self.player, None, self.dir, {}.get, None, self.dir)

    def tick(self, at: float) -> dict:
        with mock.patch.object(restream.time, "monotonic", return_value=at):
            self.r.tick()
        return json.loads((self.dir / "source.json").read_text())

    def test_file(self) -> None:
        one = self.tick(0)
        self.assertEqual((one["start"], one["filters"]), (10.0, ["volume=-4.0dB"]))
        self.props["time-pos"] = 11.1
        self.assertEqual(self.tick(1)["seq"], one["seq"])
        self.props["time-pos"] = 60.0  # somebody jumped
        two = self.tick(2)
        self.assertEqual((two["seq"], two["start"]), (one["seq"] + 1, 60.0))
        self.props["pause"] = True
        self.assertEqual(self.tick(3)["seq"], two["seq"])
        self.props["pause"] = False
        self.assertEqual(self.tick(30)["seq"], two["seq"] + 1)  # from its place again
        self.props.update({"path": "/media/usb/b.mp3", "time-pos": 0.4})
        self.assertTrue(self.tick(31)["follows"])

    def test_a_failed_lookup_is_not_for_good(self) -> None:
        self.props["path"] = "http://box.lan/radio"
        with mock.patch.object(restream.lookup, "host_kind", side_effect=[None, "lan"]) as ask:
            one = self.tick(1000)
            self.assertTrue(one["public"])
            self.assertEqual(self.tick(1001)["seq"], one["seq"])
            two = self.tick(1100)
            self.assertEqual((two["public"], two["seq"]), (False, one["seq"] + 1))
            self.tick(5000)
            self.assertEqual(ask.call_count, 2)  # yes is kept

    def test_public_once_is_never_trusted_in_the_lan(self) -> None:
        self.props["path"] = "http://radio.example/a"
        with mock.patch.object(restream.lookup, "host_kind", side_effect=["public", "lan"]) as ask:
            self.assertTrue(self.tick(1000)["public"])
            self.assertTrue(self.tick(5000)["public"])
            self.assertEqual(ask.call_count, 1)

    def test_an_address_is_never_a_title(self) -> None:
        self.props.update({"path": "http://x.example/a%20b?key=s3cret", "media-title": "a b?key=s3cret"})
        self.player.saved_state.return_value = {"meta": {"name": "My station"}}
        with mock.patch.object(self.r, "_is_lan", return_value=False):
            self.assertEqual(self.tick(0)["title"], "My station")
            self.props["metadata"] = {"icy-title": "A - B"}
            self.assertEqual(self.tick(1)["title"], "A - B")
        self.props.update({"path": "ytdl://https://x.example/a%20b", "media-title": "a b"})
        self.assertEqual(self.tick(2)["title"], "My station")

    def test_nothing(self) -> None:
        self.props["idle-active"] = True
        self.assertIsNone(self.tick(0))

    def test_a_link_never_reaches_the_lan(self) -> None:
        self.props.update({"path": "ytdl://https://x", "stream-path": "https://cdn.example/a", "http-header-fields": ["A: b", "C: d\r\nE: f"]})
        s = self.tick(0)
        self.assertEqual((s["url"], s["public"], s["headers"]), ("https://cdn.example/a", True, ["A: b"]))


class Following(unittest.TestCase):
    """Which source the engine takes, without any sound."""

    def setUp(self) -> None:
        self.plays = plays = []

        class NoMixer:
            now, error, paused = None, "", False

            def __init__(self, *a) -> None:
                pass

            def play(self, src) -> None:
                plays.append(src and src["seq"])

            def close(self) -> None:
                pass

        for name, new in (("Mixer", NoMixer), ("Server", mock.Mock()), ("BACKOFF_S", (0, 0, 0))):
            p = mock.patch.object(eng, name, new)
            p.start()
            self.addCleanup(p.stop)
        self.e = eng.Engine({**restream.DEFAULTS, "name": "T", "password": "", "format": "auto", "server": "direct"})

    def test_the_codec_comes_a_moment_later(self) -> None:
        self.e.follow(source("fm", seq=1, kind="fm", live=True))
        self.e.follow(source("/a.wav", seq=2))
        self.e.follow(source("/a.wav", seq=2, codec="pcm_s16le"))
        self.assertEqual(self.plays, [1, 2])

    def test_an_outage_keeps_the_original(self) -> None:
        jobs = []

        class Job:
            def __init__(self, src, args) -> None:
                jobs.append(1)
                data = [b"x"] if len(jobs) in works else []
                self.proc = mock.Mock()
                self.proc.stdout.read = lambda n: data.pop() if data else b""

            def why(self) -> str:
                return "Connection refused"

            finish = close = lambda self: None

        s = source("http://x/", kind="url", live=True, codec="mp3", url="http://x/", agent="a", headers=[], public=True)
        with mock.patch.object(eng, "Job", Job):
            for works, gives_up in (({1}, False), (set(), True)):  # a station that went away; one that never came
                jobs.clear()
                c = eng.Copier(mock.Mock(), s)
                end = time.monotonic() + 10
                while len(jobs) < 6 and c.thread.is_alive() and time.monotonic() < end:
                    time.sleep(0.05)
                self.assertEqual(c.failed, gives_up)
                c.close()

    def test_started_again_in_the_middle_of_a_file(self) -> None:
        s = source("/mix.mp3", start=10.0, at=time.monotonic() - 2400)
        self.assertAlmostEqual(self.e.first(s)["start"], 2410, delta=1)
        self.assertEqual(self.e.first(s)["start"], 10.0)  # only the first one
        self.e.begun = False
        self.assertEqual(self.e.first({**s, "paused": True})["start"], 10.0)


class HubTest(unittest.TestCase):
    def test_another_codec_lets_everyone_go(self) -> None:
        h = eng.Hub()
        h.begin("mp3", ("copy", "mp3", 44100, 2))
        s = h.join()
        h.begin("mp3", ("copy", "mp3", 44100, 2))  # the next station, the same kind
        h.write(b"abc")
        self.assertEqual(s.get(0), b"abc")
        h.begin("aac", ("copy", "aac", 44100, 2))
        self.assertIsNone(s.get(0))

    def test_a_slow_listener_is_let_go(self) -> None:
        h = eng.Hub()
        h.begin("mp3", ("a",))
        s = h.join()
        h.write(bytes(eng.BEHIND_BYTES + 1))
        self.assertIsNone(s.get(0))

    def test_title_block(self) -> None:
        b = eng.icy_block("It's")
        self.assertEqual(len(b), 1 + b[0] * 16)
        self.assertIn("StreamTitle='It\u2019s';".encode(), b)
        self.assertEqual(len(eng.icy_block("é" * 9000)), 1 + 255 * 16)


class LiveInput(unittest.TestCase):
    def test_copy_never_waits_and_keeps_whole_frames(self) -> None:
        import importlib.util

        spec = importlib.util.spec_from_file_location("codec_meter", Path(__file__).parents[1] / "scripts/codec_meter.py")
        meter = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(meter)
        with tempfile.TemporaryDirectory() as d:
            fifo = f"{d}/f"
            os.mkfifo(fifo)
            c = meter.Copy(fifo)
            c.write(b"abcd")  # nobody reads: nothing happens
            self.assertEqual(c.fd, -1)
            r = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
            c.look_at = 0
            frame = bytes(range(4))
            for _ in range(60):
                c.write(frame * 1001)  # more than the pipe holds
            got = os.read(r, 1 << 20)
            c.write(frame * 10)
            got += os.read(r, 1 << 20)
            self.assertEqual(got, frame * (len(got) // 4))
            os.close(r)
            c.write(frame)
            self.assertEqual(c.fd, -1)


@unittest.skipUnless(HAVE, "needs ffmpeg")
class RealAudio(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.dir = Path(tempfile.mkdtemp())
        for name, freq, codec in (("a.mp3", 440, "libmp3lame"), ("b.opus", 880, "libopus"), ("c.wav", 660, "pcm_s16le"), ("d.flac", 550, "flac")):
            subprocess.run(["ffmpeg", "-loglevel", "error", "-f", "lavfi", "-i", f"sine={freq}:d=60:r=48000", "-ac", "2", "-c:a", codec,
                            str(cls.dir / name)], check=True)

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.dir)

    def engine(self, **cfg) -> tuple[eng.Engine, str]:
        for last in (False, False, False, False, True):
            full = {**restream.DEFAULTS, "name": "Test", "password": "", "port": free_port(), **cfg}
            try:
                e = eng.Engine(full)
                break
            except OSError as exc:  # another test took the port in between
                if last or exc.errno != errno.EADDRINUSE:
                    raise
        cfg = full

        def stop() -> None:
            for x in (e.copier, e.mixer):
                if x:
                    x.close()
            if isinstance(e.out, eng.Server):
                e.out.shutdown()
                e.out.server_close()

        self.addCleanup(stop)
        return e, f"http://127.0.0.1:{cfg['port']}/live"

    def hear(self, url: str, seconds: float = 2.5) -> tuple[str, dict, bytes]:
        with urllib.request.urlopen(url, timeout=15) as r:
            end, data = time.monotonic() + seconds, b""
            while time.monotonic() < end:
                data += r.read1(65536)
            kind = r.headers["Content-Type"]
        out = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_name,sample_rate", "-of", "json", "-"],
                             input=data, capture_output=True, check=False)
        return kind, json.loads(out.stdout)["streams"][0], data

    def test_original_changes_with_the_source(self) -> None:
        e, url = self.engine(format="auto", encode_format="mp3")
        for i, (name, codec, kind, original) in enumerate((("a.mp3", "mp3", "audio/mpeg", True), ("b.opus", "opus", "audio/ogg", True),
                                                          ("c.wav", "mp3", "audio/mpeg", False))):
            e.follow(source(self.dir / name, seq=i + 1, codec=codec if original else "pcm_s16le"))
            got = self.hear(url)
            self.assertEqual((got[0], got[1]["codec_name"]), (kind, codec), name)
            self.assertEqual(e.status()["original"], original)

    def test_encoded_keeps_the_listener(self) -> None:
        e, url = self.engine(format="opus", bitrate=64)
        e.follow(None)
        got = []
        t = threading.Thread(target=lambda: got.append(self.hear(url, 7)))
        t.start()
        time.sleep(1.5)
        e.follow(source(self.dir / "a.mp3", seq=1))
        time.sleep(2.5)
        e.follow(source(self.dir / "d.flac", seq=2))
        t.join()
        data = got[0][2]
        pcm = subprocess.run(["ffmpeg", "-loglevel", "error", "-i", "-", "-ac", "1", "-ar", "8000", "-f", "s16le", "-"],
                             input=data, capture_output=True, check=True).stdout
        from array import array

        tones = set()
        for i in range(0, len(pcm) - 8000, 8000):  # half seconds: zero crossings tell the tone
            a = array("h", pcm[i:i + 8000])
            tones.add(round(sum((x < 0) != (y < 0) for x, y in zip(a, a[1:])) / 10) * 10 if max(a) > 500 else 0)
        self.assertIn(0, tones)
        self.assertTrue({440, 550} <= tones, tones)

    def test_late_listener_gets_the_headers(self) -> None:
        for fmt in ("flac", "vorbis"):
            e, url = self.engine(format=fmt)
            e.follow(source(self.dir / "a.mp3"))
            time.sleep(4)
            self.assertEqual(self.hear(url, 1.5)[1]["codec_name"], fmt)

    def test_other_addresses(self) -> None:
        _e, url = self.engine()
        with self.assertRaises(urllib.error.HTTPError) as c:
            urllib.request.urlopen(url.replace("/live", "/other"), timeout=5)
        self.assertEqual(c.exception.code, 404)
        c.exception.close()
        with urllib.request.urlopen(url + ".m3u", timeout=5) as r:
            self.assertEqual(r.read().decode().strip(), url)

    def test_icecast_connects_again_for_another_codec(self) -> None:
        srv = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(srv.close)
        seen = []

        def serve() -> None:
            while True:
                try:
                    c, _ = srv.accept()
                except OSError:
                    return
                threading.Thread(target=one, args=(c,), daemon=True).start()

        def one(c) -> None:
            with c:
                head = b""
                while b"\r\n\r\n" not in head:
                    head += c.recv(4096)
                text = head.decode()
                seen.append(text)
                if text.startswith("PUT"):
                    c.sendall(b"HTTP/1.1 100 Continue\r\n\r\n")
                    try:
                        while c.recv(65536):
                            pass
                    except OSError:
                        pass

        threading.Thread(target=serve, daemon=True).start()
        e, _ = self.engine(format="auto", server="internal", host="127.0.0.1", host_port=srv.getsockname()[1], password="pw")
        for i, (name, codec) in enumerate((("a.mp3", "mp3"), ("b.opus", "opus"))):
            e.follow(source(self.dir / name, seq=i + 1, codec=codec))
            time.sleep(4)
        puts = [t for t in seen if t.startswith("PUT /live ")]
        self.assertEqual(["audio/mpeg" in puts[0], "audio/ogg" in puts[1], len(puts)], [True, True, 2])
        self.assertIn("Authorization: Basic c291cmNlOnB3", puts[0])
        self.assertTrue(any("/admin/metadata" in t and "song=A+song" in t for t in seen))


if __name__ == "__main__":
    unittest.main()
