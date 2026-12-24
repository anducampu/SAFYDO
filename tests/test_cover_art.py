"""Cover art: found inside a file, beside it, or behind a link (needs ffmpeg).

Run from the repo root: python3 -m unittest tests.test_cover_art
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import cover_art as ca
from backend.services import station_lookup


def ff(*args: str) -> None:
    subprocess.run(["ffmpeg", "-v", "error", "-y", *args], check=True, timeout=30)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("prlimit"), "needs ffmpeg")
class CoverArt(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "music"
        self.dir.mkdir()
        patch = mock.patch.object(ca, "CACHE_DIR", Path(tmp.name) / "covers")
        patch.start()
        self.addCleanup(patch.stop)
        self.pic = Path(tmp.name) / "pic.jpg"
        self.song = self.dir / "a, song: 50% [x].flac"
        ff("-f", "lavfi", "-i", "color=red:s=600x400", "-frames:v", "1", str(self.pic))
        ff("-f", "lavfi", "-i", "anullsrc", "-t", "0.2", str(self.song))

    def test_none(self) -> None:
        self.assertIsNone(ca.for_file(str(self.song)))
        self.assertIsNone(ca.for_file(str(self.dir)))
        self.assertIsNone(ca.for_file(str(self.dir / "gone.mp3")))

    def test_inside(self) -> None:
        song = self.dir / "b.flac"
        ff("-i", str(self.song), "-i", str(self.pic), "-map", "0", "-map", "1", "-c:a", "copy",
           "-c:v", "copy", "-disposition:v", "attached_pic", str(song))
        art = ca.for_file(str(song))
        self.assertEqual(art.read_bytes()[16:24], (320).to_bytes(4, "big") + (213).to_bytes(4, "big"))
        with mock.patch.object(ca, "_ffmpeg", side_effect=AssertionError):  # second time: from RAM
            self.assertEqual(ca.for_file(str(song)), art)

    def test_beside_but_never_through_a_link(self) -> None:
        os.symlink(self.pic, self.dir / "cover.jpg")
        self.assertIsNone(ca.for_file(str(self.song)))
        shutil.copy(self.pic, self.dir / "Folder.JPG")
        self.assertIsNotNone(ca.for_file(str(self.song)))

    def test_a_playlist_posing_as_music_or_picture_is_refused(self) -> None:
        for name in ("evil.mp3", "cover.jpg"):
            (self.dir / name).write_text(f"ffconcat version 1.0\nfile '{self.pic}'\n")
        self.assertIsNone(ca.for_file(str(self.dir / "evil.mp3")))

    def test_thumbnail(self) -> None:
        def answer(ctype: str, body: bytes):
            return lambda url, **kw: station_lookup._Resp(url, 200, {"Content-Type": ctype}, body)

        url = "https://example.org/t.jpg"
        with mock.patch.object(station_lookup, "_open", answer("text/html", b"<html>")):
            self.assertIsNone(ca.for_thumbnail(url))
        with mock.patch.object(station_lookup, "_open", answer("image/jpeg", self.pic.read_bytes())):
            self.assertIsNotNone(ca.for_thumbnail(url))
        for bad in (None, "", "file:///etc/passwd", "http://127.0.0.1/x.jpg"):
            self.assertIsNone(ca.for_thumbnail(bad))

    def test_keeps_only_the_newest(self) -> None:
        for i in range(ca.KEEP + 3):
            ca._cached(str(i), lambda: b"\x89PNG")
        self.assertEqual(len(list(ca.CACHE_DIR.iterdir())), ca.KEEP)


if __name__ == "__main__":
    unittest.main()
