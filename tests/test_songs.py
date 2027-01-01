"""Song history: which titles count, when, and what is kept.

The titles are what the stations really sent on 2026-12-27.
Run from the repo root: python3 -m unittest tests.test_songs
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.services import songs as mod

SONGS = (
    ("Robbie Williams - Feel", "RIVIERA RADIO Monte Carlo", "Riviera Radio", None),
    ("MagicFM - Michael Buble - It's Beginning To Look A Lot Like Christmas", "MAGIC FM", "",
     "Michael Buble - It's Beginning To Look A Lot Like Christmas"),
    ("RockFM - SUPERTRAMP - BREAKFAST IN AMERICA", "ROCK FM", "", "SUPERTRAMP - BREAKFAST IN AMERICA"),
    ("KissFM - Costi x Emilia x Jay Maly - Bombon Bebe", "KISS FM", "", "Costi x Emilia x Jay Maly - Bombon Bebe"),
    ("Kiss - I Was Made For Lovin' You", "KISS FM", "", None),
    ("IN OCHII LUI - AMNA", "NATIONAL FM", "National", None),
    ("181.fm - 311 - Amber", "181.fm", "", "311 - Amber"),
    ("Stanley Clarke Trio - Sakura, Sakura", "Jazz24", "", None),
    ("Morgan Seatree, Florence + The Machine - Say My Name [Radio Edit Remix] ", "181.fm UK Top40", "181.FM UK top 40",
     "Morgan Seatree, Florence + The Machine - Say My Name [Radio Edit Remix]"),
    ('Franz Liszt - "Eglogue" aus "Années de Pèlerinage"', "Radio Swiss Classic", "Swiss Classic D", None),
    ("Black Fire (Vinyl) by Andrew Hill - Adroit Jazz Underground on walmradio.com", "Adroit Jazz Underground",
     "Adroit Jazz Underground", "Black Fire (Vinyl) by Andrew Hill"),
    ("Didn't We by Dionne Warwick - Classic Vinyl on walmradio.com", "Classic Vinyl HD", "Classic Vinyl HD",
     "Didn't We by Dionne Warwick"),
    ("Bonus Points~Table For One~Table For One [Single]~2018", "MC2 Cafè Del Mar Collection [IT]", "",
     "Bonus Points - Table For One"),
)
NOT_SONGS = (
    ("", "IBIZA GLOBAL RADIO", ""), ("AD 5", "Absolute Radio 90s", ""), ("10410 - 10410", "Nostalgie HQ", ""),
    ("VRR_VIRGIN RADIO ROMANIA_ID 10_rev/", "VIRGIN RADIO ROMANIA", "VirginRadio_aac"),
    ("Europe 1 - La radio libre", "Europe 1", "Europe 1"), ("BBC World Service Online", "BBC World Service", "BBC Radio"),
    ("Register to PREMIUM #MoreMusic", "Vanilla Radio Deep Flavors", ""),
    ("7511 - LOS40 Dance In Sessions", "LOS40 Dance", "LOS40_DANCE"),
    ("Radio Cafe - Muzica de Poveste", "Radio Cafe Romania", "Radio Cafe Romania"),
    ("Housuh In De Pauzuh - Mix", "SLAM! HOUSUH IN DE PAUZUH", ""), ("MC2 Buddha Bar Collection~~~2026", "MC2 Buddha Bar Collection", ""),
    ("NTS 2 - TROTH (R)", "NTS Radio 2", "NTS 2"), (None, "x", ""),
)


class Titles(unittest.TestCase):
    def test_songs(self) -> None:
        for raw, name, icy, want in SONGS:
            with self.subTest(raw):
                self.assertEqual(mod.song(raw, [name, icy]), want or raw.strip())

    def test_the_rest(self) -> None:
        for raw, name, icy in NOT_SONGS:
            with self.subTest(raw):
                self.assertEqual(mod.song(raw, [name, icy]), "")


class History(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.now, self.on = 1_800_000_000.0, True
        self.props = {"idle-active": False, "pause": False}
        self.meta = {"icy-title": "Queen - Radio Ga Ga", "icy-name": "Heart 80s"}
        self.saved = {"source": "stream", "meta": {"name": "Heart 80s"}}
        self.radio = SimpleNamespace(listening=False)
        self.songs = self.new()

    def new(self) -> mod.Songs:
        player = SimpleNamespace(
            mpv=SimpleNamespace(available=lambda: True, get_property_safe=lambda k, d=None: self.props.get(k, d),
                                _metadata_dict=lambda: self.meta),
            radio=self.radio, saved_state=lambda: self.saved, _is_live=lambda s: s["source"] == "stream")
        return mod.Songs(player, self.dir, lambda: self.on, lambda: self.now)

    def play(self, seconds: float) -> None:
        for _ in range(int(seconds / mod.LOOK_S)):
            self.songs.look()
            self.now += mod.LOOK_S

    def test_the_clock_is_set_while_a_song_plays(self) -> None:
        self.play(10)
        self.now += 86400 * 3
        self.play(15)
        self.assertEqual(self.titles(), [])
        self.play(15)
        self.assertGreater(self.songs.lists()["recent"][0]["at"], 1_800_000_000 + 86400 * 3 - 1)

    def titles(self) -> list[str]:
        return [x["title"] for x in self.songs.lists()["recent"]]

    def test_heard_long_enough_and_once(self) -> None:
        self.play(15)
        self.assertEqual(self.titles(), [])
        self.assertEqual(self.songs.status()["title"], "Queen - Radio Ga Ga")  # can be liked at once
        started = self.now - 15
        self.play(200)
        self.assertEqual(self.titles(), ["Queen - Radio Ga Ga"])
        self.assertEqual(self.songs.lists()["recent"][0]["at"], int(started))
        self.meta = {**self.meta, "icy-title": "AD 5"}
        self.play(60)
        self.meta = {**self.meta, "icy-title": "Queen - Radio Ga Ga"}  # after the advert
        self.play(60)
        self.assertEqual(len(self.titles()), 1)
        self.meta = {**self.meta, "icy-title": "Sting - Russians"}
        self.play(60)
        self.assertEqual(self.titles(), ["Sting - Russians", "Queen - Radio Ga Ga"])

    def test_not_radio(self) -> None:
        for change in ({"pause": True}, {"idle-active": True}):
            self.props = {"idle-active": False, "pause": False, **change}
            self.play(60)
        self.props = {"idle-active": False, "pause": False}
        self.saved = {"source": "usb"}
        self.play(60)
        self.saved, self.on = {"source": "stream"}, False
        self.play(60)
        self.assertIsNone(self.songs.status())
        self.assertEqual(self.titles(), [])

    def test_fm(self) -> None:
        rds = {"ps": "RADIO X", "rt": "Radio X - the best", "rt_plus": {}}
        self.radio.listening, self.radio.display_name = True, lambda: "RADIO X"
        self.radio.rds = SimpleNamespace(snapshot=lambda: rds)
        self.play(60)
        self.assertEqual(self.titles(), [])
        rds["rt_plus"] = {"artist": "Sade", "title": "Smooth Operator"}
        self.play(60)
        self.assertEqual(self.titles(), ["Sade - Smooth Operator"])

    def test_kept(self) -> None:
        self.play(60)
        self.assertFalse(self.songs.file.exists())  # not a write per song
        self.songs.stop()
        with open(self.songs.file, "a") as fh:
            fh.write('{"at": 18000')  # a power cut
        self.songs.like("Queen - Radio Ga Ga", "Heart 80s", True)
        self.songs = self.new()
        self.meta = {**self.meta, "icy-title": "Sting - Russians"}
        self.play(60)
        self.songs.stop()
        self.songs = self.new()
        self.assertEqual(self.titles(), ["Sting - Russians", "Queen - Radio Ga Ga"])
        self.assertTrue(self.songs.lists()["recent"][1]["liked"])
        self.songs.clear()
        self.songs = self.new()
        self.assertEqual((self.titles(), len(self.songs.lists()["liked"])), ([], 1))
        self.songs.like("QUEEN - Radio Ga Ga", "", False)
        self.assertEqual(json.loads(self.songs.liked_file.read_text()), [])

    def test_bad_likes(self) -> None:
        for title in ("", "  ", " - "):
            with self.assertRaises(ValueError):
                self.songs.like(title, "", True)

    def test_the_file_stays_small(self) -> None:
        self.songs.file.write_text("".join(json.dumps({"at": i + 1, "title": f"A - {i}"}) + "\n" for i in range(2500)))
        self.songs = self.new()
        self.assertEqual((len(self.titles()), self.titles()[0]), (1000, "A - 2499"))
        self.assertEqual(len(self.songs.file.read_text().splitlines()), 1000)


if __name__ == "__main__":
    unittest.main()
