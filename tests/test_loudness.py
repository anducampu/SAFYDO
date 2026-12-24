"""Equal loudness: the gain rules, the measuring order and what is kept.

Run from the repo root: python3 -m unittest tests.test_loudness
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import loudness as ld
from backend.services import stream_info as si

FFMPEG = """size=N/A time=00:00:12.10 bitrate=N/A speed=24x
size=N/A time=00:00:{t} bitrate=N/A speed=24.7x
[Parsed_ebur128_0 @ 0x1] Summary:

  Integrated loudness:
    I:         {i} LUFS
    Threshold: -21.4 LUFS

  Loudness range:
    LRA:         4.0 LU

  Sample peak:
    Peak:       {p} dBFS
"""


class FakeMpv:
    path, stalled = None, False

    def available(self):
        return True

    def get_property_safe(self, name, default=None):
        return {"path": self.path, "paused-for-cache": self.stalled}.get(name, default)


class FakePlayer:
    def __init__(self) -> None:
        self.mpv, self.db = FakeMpv(), 0.0
        self.streams = [{"id": c, "name": c.upper(), "url": f"http://x/{c}"} for c in "abcde"]

    def list_streams(self, include_disabled=False):
        return [dict(s) for s in self.streams]

    def get_stream(self, sid):
        return next((s for s in self.streams if s["id"] == sid), None)

    def set_gain(self, part, db):
        self.db = db

    def gain(self, part):
        return self.db


class Rules(unittest.TestCase):
    def test_parse(self):
        self.assertEqual(ld.parse(FFMPEG.format(i="-11.3", p="-0.5", t="52.99")), (-11.3, -0.5, 52.99))
        self.assertIsNone(ld.parse(FFMPEG.format(i="-70.0", p="-90.0", t="52.99")))  # silence
        self.assertIsNone(ld.parse(FFMPEG.format(i="-9.0", p="-0.5", t="02.60")))  # a jingle
        self.assertIsNone(ld.parse("Invalid data found"))

    def test_gain(self):
        self.assertEqual(ld.gain_db(-18, -8.5, 1.7), -9.5)
        self.assertEqual(ld.gain_db(-18, -21.5, -0.1), 0.0)  # its peaks leave no room
        self.assertEqual(ld.gain_db(-18, -21.5, -3.0), 2.0)
        self.assertEqual(ld.gain_db(-14, -34.2, -17.8), 12.0)  # mpv's limit
        self.assertEqual(ld.gain_db(-18, -25.0, None), 0.0)  # unknown peaks: never up


class Service(unittest.TestCase):
    def setUp(self):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        self.dir, self.now = Path(d.name), 1_000_000.0
        self.cfg = {"loudness.enabled": "true"}
        self.player = FakePlayer()
        self.level = {"http://x/a": -8.0, "http://x/b": -12.0, "http://x/c": -20.0, "http://x/d": -10.0, "http://x/e": -14.0}
        self.asked = []
        release = mock.patch.object(ld.station_lookup, "release_memory")
        release.start()
        self.addCleanup(release.stop)
        self.s = self.service()

    def service(self):
        def fetch(url):
            self.asked.append(url)
            if url not in self.level:
                raise OSError("down")
            return url.encode()

        return ld.Loudness(self.player, self.dir, self.cfg.get, self.cfg.__setitem__, fetch,
                           lambda b: (self.level[b.decode()], -6.0, 50.0), lambda: self.now)

    def run_all(self):
        while self.s.step():
            pass

    def test_every_station_then_two_more_samples(self):
        self.player.mpv.path = "http://x/e"
        self.s.step()
        self.assertIn("http://x/e", self.asked)  # what plays comes first
        self.run_all()
        self.assertEqual(sorted(self.asked), sorted(self.level))
        self.level["http://x/a"] = -11.0
        for _ in range(4):
            self.now += ld.SAMPLE_GAP_S + 1
            self.run_all()
        self.assertEqual(len(self.asked), 15)  # three each, and then it is quiet
        self.assertEqual(self.s.gain_for("http://x/a"), -8.0)  # (-8 -11 -11) / 3 = -10

    def test_gains(self):
        self.assertEqual(self.s.gain_for("http://x/a"), -6.5)  # nothing measured: the usual level
        self.run_all()
        self.assertEqual(self.s.gain_for("http://x/a"), -10.0)
        self.assertEqual(self.s.gain_for("http://x/c"), 2.0)
        self.assertEqual(self.s.gain_for("/media/usb/a.mp3"), -6.0)  # as the typical station (-12)
        self.assertEqual(self.s.gain_for(None), -6.0)
        self.s.configure(target="loud")
        self.assertEqual(self.s.gain_for("http://x/a"), -6.0)
        self.player.mpv.path = "http://x/a"
        self.s.configure(enabled=False)
        self.assertEqual((self.s.gain_for("http://x/a"), self.player.db), (0.0, 0.0))
        self.s.configure(enabled=True)
        self.assertEqual(self.player.db, -6.0)  # at once, to what plays
        with self.assertRaises(ValueError):
            self.s.configure(target="max")

    def test_a_busy_mpv_at_the_start(self):
        self.s.apply = mock.Mock(side_effect=TimeoutError("mpv IPC busy"))
        self.s._wake.wait = lambda s: None
        self.s.step = mock.Mock(side_effect=lambda: self.s._stop.set())
        self.s._loop()
        self.s.step.assert_called_once()

    def test_a_dead_station_waits(self):
        del self.level["http://x/b"]
        self.run_all()
        self.run_all()
        self.assertEqual(self.asked.count("http://x/b"), 1)
        row = next(r for r in self.s.status()["stations"] if r["id"] == "b")
        self.assertEqual((row["failed"], row["gain"]), (True, None))
        self.level["http://x/b"], self.now = -9.0, self.now + ld.RETRY_S + 1
        self.run_all()
        self.assertEqual(self.s.gain_for("http://x/b"), -9.0)

    def test_kept_and_pruned(self):
        self.run_all()
        self.assertEqual(self.service().gain_for("http://x/a"), -10.0)
        self.player.streams[0]["url"] = "http://x/new"  # another address is another stream
        self.level["http://x/new"] = -9.0
        self.run_all()
        kept = json.loads((self.dir / "loudness.json").read_text())["stations"]
        self.assertIn("http://x/new", kept)
        self.assertNotIn("http://x/a", kept)
        (self.dir / "loudness.json").write_text('{"stations": {"u": {"lufs": "x"}}}')
        self.assertEqual(self.service()._data, {})

    def test_measure_again(self):
        self.run_all()
        self.level["http://x/a"] = -16.0
        self.s.measure_again("a")
        self.run_all()
        self.assertEqual(self.s.gain_for("http://x/a"), -2.0)
        with self.assertRaises(KeyError):
            self.s.measure_again("zz")
        self.s.measure_again()
        self.assertEqual(self.s._data, {})


class Sample(unittest.TestCase):
    """Playlists and HLS, without a network."""

    def sample(self, pages, url="http://x/s"):
        def grab(u, public_only, max_bytes=0, seconds=0, agent=None):
            self.assertEqual(agent, "libmpv")
            return si._Chunk(u, "", pages[u][:max_bytes], None) if u in pages else None

        with mock.patch.object(si, "_grab", grab), mock.patch.object(si.lookup, "host_is_lan", lambda u: False):
            return si.audio_sample(url, 5, 1000, "libmpv")

    def test_kinds(self):
        self.assertEqual(self.sample({"http://x/s": b"\xff\xfbaudio"}), b"\xff\xfbaudio")
        self.assertIsNone(self.sample({"http://x/s": b"<html>"}))
        self.assertIsNone(self.sample({}))
        master = b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=64000\nlow.m3u8\n#EXT-X-STREAM-INF:BANDWIDTH=128000\nhigh.m3u8\n"
        media = b'#EXTM3U\n#EXT-X-MAP:URI="i.mp4"\n' + b"".join(b"#EXTINF:6,\n%d.m4s\n" % i for i in range(12))
        pages = {"http://x/s": master, "http://x/high.m3u8": media, "http://x/i.mp4": b"I",
                 **{f"http://x/{i}.m4s": b"%x" % i for i in range(12)}}
        self.assertEqual(self.sample(pages), b"I456789ab")
        pages["http://x/high.m3u8"] = b'#EXTM3U\n#EXT-X-KEY:METHOD=AES-128,URI="k"\n1.m4s\n'
        self.assertIsNone(self.sample(pages))
        self.assertIsNone(self.sample({"http://x/s": b"#EXTM3U\n#EXT-X-STREAM-INF:BANDWIDTH=1\ns\n"}))  # points at itself


if __name__ == "__main__":
    unittest.main()
