"""Station sync between two boxes: the merge, and two real services talking HTTP.

Run from the repo root: python3 -m unittest tests.test_station_sync
"""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

from backend.services import station_lookup, station_sync as ss
from backend.services.player import PlayerService

PNG = (b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x40\x00\x00\x00\x40\x08\x06\x00\x00\x00" + b"\0" * 40)


def st(sid, url=None, **kw):
    return {"id": sid, "name": kw.pop("name", sid.upper()), "url": url or f"http://x/{sid}", "genre": "VA",
            "category": "Radio", "favorite": False, **kw}


def ids(streams):
    return [s["id"] for s in streams]


class Merge(unittest.TestCase):
    def go(self, local, peer, base=None, fav=False, **kw):
        b = None if base is None else ss.base_of(base, fav)
        r = ss.merge(local, peer, b, fav, **kw)
        self.assertEqual(ids(r["local"]), ids(r["peer"]))
        # Settled: merging the result again changes nothing.
        again = ss.merge(r["local"], r["peer"], ss.base_of(r["local"], fav), fav)
        self.assertEqual((again["local"], again["peer"]), (r["local"], r["peer"]))
        return r

    def test_first_sync_is_everything_from_both(self):
        r = self.go([st("a"), st("b")], [st("b"), st("c")])
        self.assertEqual(set(ids(r["local"])), {"a", "b", "c"})

    def test_add_and_delete_both_ways(self):
        base = [st("a"), st("b"), st("c")]
        r = self.go([st("a"), st("c"), st("d")], [st("a"), st("b"), st("e")], base)
        self.assertEqual(set(ids(r["local"])), {"a", "d", "e"})
        self.assertEqual((r["removed_here"], r["removed_there"]), (["C"], ["B"]))

    def test_edits_both_ways_and_this_box_wins_a_clash(self):
        base = [st("a", name="A"), st("b", name="B"), st("c", name="C")]
        r = self.go([st("a", name="A1"), st("b", name="B"), st("c", name="mine")],
                    [st("a", name="A"), st("b", name="B2"), st("c", name="theirs")], base)
        self.assertEqual([s["name"] for s in r["peer"]], ["A1", "B2", "mine"])

    def test_removed_field_is_removed(self):
        base = [st("a", color="#112233", disabled=True)]
        r = self.go([st("a", color="#112233", disabled=True)], [st("a")], base)
        self.assertNotIn("color", r["local"][0])
        self.assertNotIn("disabled", r["local"][0])

    def test_edited_station_survives_a_delete(self):
        r = self.go([st("a", name="new")], [], [st("a", name="old")])
        self.assertEqual(ids(r["peer"]), ["a"])

    def test_heart_or_scan_is_not_an_edit(self):
        r = self.go([st("a", favorite=True, codec="MP3", bitrate=128)], [], [st("a")])
        self.assertEqual(r["local"], [])

    def test_same_station_under_two_ids(self):
        r = self.go([st("bbc", "http://b")], [st("bbc-2", "http://b", homepage="http://h", favorite=True)])
        self.assertEqual(ids(r["peer"]), ["bbc"])
        self.assertEqual(r["local"][0]["homepage"], "http://h")
        self.assertTrue(r["peer"][0]["favorite"])
        self.assertFalse(r["local"][0]["favorite"])

    def test_two_stations_under_one_id(self):
        r = self.go([st("kiss", "http://1")], [st("kiss", "http://2")])
        self.assertEqual({s["url"] for s in r["local"]}, {"http://1", "http://2"})

    def test_new_address_and_a_new_station_with_the_old_one(self):
        base = [st("x", "http://1")]
        for peer in ([st("x", "http://2"), st("y", "http://1")], [st("y", "http://1"), st("x", "http://2")]):
            r = self.go(base, peer, base)
            for side in ("local", "peer"):
                self.assertEqual({s["id"]: s["url"] for s in r[side]}, {"x": "http://2", "y": "http://1"})

    def test_renamed(self):
        before = [st("jazz-2", "http://j"), st("kiss", "http://2"), st("a", "http://old"), st("b", "http://b")]
        after = [st("jazz", "http://j"), st("kiss", "http://1"), st("kiss-2", "http://2"), st("a", "http://new"), st("b", "http://b")]
        self.assertEqual(ss.renamed(before, after), {"jazz-2": "jazz", "kiss": "kiss-2"})

    def test_new_address_is_an_edit(self):
        r = self.go([st("a", "http://old", codec="MP3")], [st("a", "http://new", codec="AAC")], [st("a", "http://old")])
        self.assertEqual((r["local"][0]["url"], r["local"][0]["codec"]), ("http://new", "AAC"))

    def test_measurements_stay_per_box_and_gaps_fill(self):
        r = self.go([st("a", codec="FLAC", bitrate=900), st("b")], [st("a", codec="FLAC", bitrate=800), st("b", codec="MP3")],
                    [st("a"), st("b")])
        self.assertEqual((r["local"][0]["bitrate"], r["peer"][0]["bitrate"]), (900, 800))
        self.assertEqual(r["local"][1]["codec"], "MP3")

    def test_favorites(self):
        a, b = [st("a", favorite=True), st("b")], [st("a"), st("b", favorite=True)]
        r = self.go(a, b, a)  # separate
        self.assertEqual([s["favorite"] for s in r["local"] + r["peer"]], [True, False, False, True])
        # Switched on: the base says nothing about hearts yet, so both boxes' count.
        r = ss.merge(a, b, ss.base_of(a, False), True)
        self.assertEqual([s["favorite"] for s in r["local"] + r["peer"]], [True] * 4)
        r = self.go([st("a")], [st("a", favorite=True)], [st("a", favorite=True)], fav=True)
        self.assertFalse(r["peer"][0]["favorite"])

    def test_order(self):
        base = [st(i) for i in "abc"]
        moved = [st(i) for i in "cab"]
        self.assertEqual(ids(self.go(base, moved, base)["local"]), list("cab"))
        self.assertEqual(ids(self.go(moved, base, base)["local"]), list("cab"))
        added = [st("a"), st("x"), st("b"), st("c")]
        self.assertEqual(ids(self.go(moved, added, base)["local"]), list("caxb"))

    def test_restore(self):
        base = [st(i) for i in "abcdefgh"]
        r = self.go(base, base[:1], base, restore=True)
        self.assertEqual(len(r["peer"]), 8)
        self.assertTrue(ss.too_many(7, 8))
        self.assertFalse(ss.too_many(10, 105))


class Box:
    """A box: the real PlayerService list code and sync service behind HTTP."""

    def __init__(self, name, streams):
        self.dir = tempfile.TemporaryDirectory()
        root = Path(self.dir.name)
        (root / "config").mkdir()
        self.logos = root / "logos"
        self.logos.mkdir()
        self.player = PlayerService.__new__(PlayerService)
        self.player.streams_path = root / "config" / "streams.json"
        self.player._streams_lock = threading.RLock()
        self.player._streams_cache = self.player._streams_rev = None
        self.cfg = {}
        self.sync = ss.StationSync(self.player, root, self.cfg.get, self.cfg.__setitem__, lambda: name)
        self.id = name
        self.writes = 0
        write = self.player._write_streams

        def counted(s):
            self.writes += 1
            write(s)

        self.player.streams_path.write_text(json.dumps({"streams": streams}))
        self.player._write_streams = counted

    def on(self):
        """This box's own logo folder and machine id."""
        return mock.patch.multiple(ss, own_id=lambda: self.id), mock.patch.object(station_lookup, "LOGO_DIR", self.logos)

    def run(self, fn, *args):
        a, b = self.on()
        with a, b:
            return fn(*args)

    def ids(self):
        return ids(self.player.list_streams(include_disabled=True))


class TwoBoxes(unittest.TestCase):
    def setUp(self):
        self.a = Box("aa", [st("a"), st("b")])
        self.b = Box("bb", [st("b"), st("c")])
        self.addCleanup(self.a.dir.cleanup)
        self.addCleanup(self.b.dir.cleanup)
        self.a.sync._request = self.request
        self.a.cfg.update({"station_sync.enabled": "true", "station_sync.host": "peer"})
        self.before_put = lambda: None

    def request(self, host, path, data=None, ctype="", limit=0, timeout=0):
        """The other box's routes, as main.py wires them."""
        import urllib.error

        parts = urllib.parse.urlsplit(path)

        def answer():
            if parts.path.startswith("/api/logos/"):
                f = self.b.logos / parts.path.rsplit("/", 1)[1]
                if not f.is_file():
                    raise ss.SyncError("404")
                return f.read_bytes()
            if parts.path.startswith("/api/stations/sync/logo/"):
                self.assertTrue(ss.store_named_logo(parts.path.rsplit("/", 1)[1], data))
                return b"{}"
            if data is None:
                q = dict(urllib.parse.parse_qsl(parts.query))
                return json.dumps(self.b.sync.payload(q.get("rev", ""), q.get("caller", ""))).encode()
            self.before_put()
            body = json.loads(data)
            got = self.b.sync.accept(body["streams"], body["rev"])
            if got is None:
                raise urllib.error.HTTPError(path, 409, "", {}, None)
            return json.dumps(got).encode()

        return self.b.run(answer)

    def go(self):
        self.a.run(self.a.sync.run_once)

    def test_round_trip(self):
        self.go()
        self.assertEqual(self.a.ids(), self.b.ids())
        self.assertEqual(set(self.a.ids()), {"a", "b", "c"})
        n = (self.a.writes, self.b.writes)
        self.go()
        self.go()
        self.assertEqual((self.a.writes, self.b.writes), n)  # nothing changed, nothing written
        self.a.run(self.a.player.delete_stream, "b")
        self.b.run(self.b.player.add_stream, {"name": "New", "url": "http://n"})
        self.go()
        self.assertEqual(self.a.ids(), self.b.ids())
        self.assertEqual(set(self.a.ids()), {"a", "c", "new"})
        self.assertEqual(self.b.sync.status()["caller"], "aa")

    def test_alarms_follow_their_station(self):
        self.b.player.streams_path.write_text(json.dumps({"streams": [st("a-2", "http://a"), st("c")]}))
        self.a.player.streams_path.write_text(json.dumps({"streams": [st("a", "http://a")]}))
        self.b.player._streams_cache = self.a.player._streams_cache = None
        told = []
        self.b.sync._on_renamed = told.append
        self.go()
        self.assertEqual(told, [{"a-2": "a"}])

    def test_restart_keeps_the_base(self):
        self.go()
        self.b.run(self.b.player.delete_stream, "a")
        self.a.sync._seen = None  # as after a restart
        self.go()
        self.assertNotIn("a", self.a.ids())

    def test_new_card_in_the_other_box_deletes_nothing(self):
        self.go()
        self.b.player._write_streams([st("z")])
        self.b.id = "fresh"
        self.go()
        self.assertEqual(set(self.a.ids()), {"a", "b", "c", "z"})
        self.assertEqual(self.a.ids(), self.b.ids())

    def test_empty_list_deletes_nothing(self):
        self.go()
        self.b.player._write_streams([])
        self.go()
        self.assertEqual(len(self.b.ids()), 3)

    def test_mass_delete_waits_for_an_answer(self):
        many = [st(f"s{i}") for i in range(20)]
        self.a.player._write_streams(many)
        self.b.player._write_streams(many)
        self.go()
        for answer, left in ((False, 20), (True, 3)):
            self.b.player._write_streams(many[:3])
            self.go()
            self.assertEqual((self.a.sync.held["deleted_on"], self.a.sync.held["count"]), ("bb", 17))
            self.assertEqual(len(self.a.ids()), 20)
            self.a.run(self.a.sync.resolve, answer, self.a.sync.held["token"])
            self.go()
            self.assertIsNone(self.a.sync.held)
            self.assertEqual((len(self.a.ids()), len(self.b.ids())), (left, left))

    def test_answer_covers_only_what_was_shown(self):
        many = [st(f"s{i}") for i in range(20)]
        self.a.player._write_streams(many)
        self.b.player._write_streams(many)
        self.go()
        with self.assertRaises(ValueError):  # nothing held: no answer kept for later
            self.a.sync.resolve(True, "")
        self.b.player._write_streams(many[:12])
        self.go()
        token = self.a.sync.held["token"]
        self.a.sync.resolve(True, token)
        self.b.player._write_streams(many[:3])  # more gone after the question
        self.go()
        self.assertEqual((self.a.sync.held["count"], len(self.a.ids())), (17, 20))
        with self.assertRaises(ValueError):
            self.a.sync.resolve(True, token)

    def test_edit_on_the_other_box_during_the_write(self):
        self.before_put = lambda: self.b.player.add_stream({"name": "Late", "url": "http://late"})
        self.go()
        self.before_put = lambda: None
        self.go()
        self.assertEqual(self.a.ids(), self.b.ids())
        self.assertIn("late", self.a.ids())

    def test_logos_travel_both_ways(self):
        found = {"data": PNG, "ext": "png"}
        one = self.a.run(station_lookup.store_logo, found)
        two = self.b.run(station_lookup.store_logo, {"data": PNG + b"2", "ext": "png"})
        self.a.player._write_streams([st("a", logo=one)])
        with mock.patch.object(station_lookup, "LOGO_DIR", self.b.logos):
            self.b.player._write_streams([st("b", logo=two)])
        self.a.run(station_lookup.store_logo, found)
        self.go()
        for box in (self.a, self.b):
            self.assertEqual({p.name for p in box.logos.glob("*.png")}, {one, two})

    def test_settings_answer_during_a_slow_logo_and_stop_it(self):
        self.go()
        names = [self.a.run(station_lookup.store_logo, {"data": PNG + bytes([i]), "ext": "png"}) for i in range(3)]
        asked = []

        def slow(host, path, *a, **k):
            asked.append(path)
            t = threading.Thread(target=self.a.sync.configure, args=(False, None, None))
            t.start()
            t.join(5)
            self.assertFalse(t.is_alive())  # the switch isn't held up by the transfer
            return b"{}"

        self.a.sync._request = slow
        self.a.run(self.a.sync._logos, "peer", names)
        self.assertEqual(len(asked), 1)  # switched off: the others aren't sent

    def test_wrong_logo_refused(self):
        self.assertFalse(self.a.run(ss.store_named_logo, "0" * 16 + ".png", PNG))
        self.assertFalse(self.a.run(ss.store_named_logo, "../../x.png", PNG))

    def test_bad_answers_change_nothing(self):
        good = json.loads(self.b.run(lambda: json.dumps(self.b.sync.payload())))
        for bad in ({}, {**good, "version": 2}, {**good, "streams": [{"id": "a"}]}, {**good, "active": True},
                    {**good, "streams": [st("a"), st("a")]}):
            self.a.sync._request = lambda *a, **k: json.dumps(bad).encode()
            with self.assertRaises(ss.SyncError):
                self.go()
        self.assertEqual(self.a.ids(), ["a", "b"])

    def test_open_editor_keeps_synced_stations(self):
        """Saved from a page that never saw "c", and still shows deleted "b"."""
        self.a.player._write_streams([st("a"), st("c")])
        self.a.run(self.a.player.replace_streams, [st("a"), st("b")], ["a", "b"])
        self.assertEqual(self.a.ids(), ["a", "c"])
        self.a.run(self.a.player.replace_streams, [st("a")])  # a restored backup is the whole list
        self.assertEqual(self.a.ids(), ["a"])


class Http(unittest.TestCase):
    def test_a_trickling_answer_ends(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.end_headers()
                try:
                    for _ in range(100):
                        self.wfile.write(b"x")
                        self.wfile.flush()
                        time.sleep(0.05)
                except OSError:
                    pass

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        box = Box("aa", [])
        self.addCleanup(box.dir.cleanup)
        start = time.monotonic()
        with mock.patch.object(station_lookup, "host_is_lan", lambda u: True), \
                mock.patch.object(station_lookup, "host_allowed", lambda u, p: True), \
                self.assertRaises(ss.SyncError):
            box.sync._request(f"127.0.0.1:{srv.server_port}", "/", timeout=0.5)
        self.assertLess(time.monotonic() - start, 2)

    def test_only_the_lan_and_no_redirects(self):
        class H(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(302)
                self.send_header("Location", "http://example.org/")
                self.end_headers()

            def log_message(self, *a):
                pass

        srv = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.addCleanup(srv.server_close)
        self.addCleanup(srv.shutdown)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        box = Box("aa", [])
        self.addCleanup(box.dir.cleanup)
        host = f"127.0.0.1:{srv.server_port}"
        with self.assertRaises(ss.SyncError):  # loopback
            box.sync._request(host, "/")
        with self.assertRaises(ss.SyncError):  # public
            box.sync._request("8.8.8.8", "/")
        with mock.patch.object(station_lookup, "host_is_lan", lambda u: True), \
                mock.patch.object(station_lookup, "host_allowed", lambda u, p: True), \
                self.assertRaisesRegex(ss.SyncError, "302"):
            box.sync._request(host, "/")
        for bad in ("a b", "x/../y", "http://u@h", "-h"):
            with self.assertRaises(ValueError):
                box.sync.configure(None, bad, None)


if __name__ == "__main__":
    unittest.main()
