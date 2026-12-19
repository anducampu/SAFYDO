"""Folder listing and saved file playlists, on a temporary folder standing in
for the USB drive (no hardware, no mpv).

Run from the repo root: python3 -m unittest tests.test_file_playlists
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import file_playlists as fp
from backend.services import files as files_svc


class Base(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.usb = root / "usb"
        self.state = root / "state"
        for rel in ("b.mp3", "A.flac", "notes.txt", ".hidden.mp3", "sub/z.ogg", "sub/deeper/y.wav", "Other/x.mp3"):
            p = self.usb / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        self.outside = root / "elsewhere.mp3"
        self.outside.write_bytes(b"x")
        patches = [
            mock.patch.object(files_svc, "_usb_mount", return_value=self.usb),
            mock.patch.object(files_svc, "NET_BASE", root / "net"),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.addCleanup(self.tmp.cleanup)

    def names(self, paths: list[str]) -> list[str]:
        return [str(Path(p).relative_to(self.usb)) for p in paths]


class FolderFiles(Base):
    def test_flat_in_name_order_audio_only(self):
        _, paths = files_svc.folder_files("usb", "")
        self.assertEqual(self.names(paths), ["A.flac", "b.mp3"])

    def test_recursive_folder_first_then_subfolders_in_order(self):
        _, paths = files_svc.folder_files("usb", "", recursive=True)
        self.assertEqual(
            self.names(paths), ["A.flac", "b.mp3", "Other/x.mp3", "sub/z.ogg", "sub/deeper/y.wav"]
        )

    def test_escape_refused(self):
        with self.assertRaises(ValueError):
            files_svc.folder_files("usb", "../")

    def test_symlinked_folder_not_followed(self):
        (self.usb / "loop").symlink_to(self.usb, target_is_directory=True)
        _, paths = files_svc.folder_files("usb", "", recursive=True)
        self.assertFalse(any("loop" in p for p in self.names(paths)))

    def test_symlinked_file_outside_the_source_skipped(self):
        (self.usb / "evil.mp3").symlink_to(self.outside)
        (self.usb / "fine.mp3").symlink_to(self.usb / "b.mp3")
        _, paths = files_svc.folder_files("usb", "")
        names = self.names(paths)
        self.assertNotIn("evil.mp3", names)
        self.assertIn("fine.mp3", names)


class Playlists(Base):
    def setUp(self) -> None:
        super().setUp()
        self.store = fp.FilePlaylists(self.state)
        self.a = str(self.usb / "A.flac")
        self.b = str(self.usb / "b.mp3")
        self.z = str(self.usb / "sub/z.ogg")

    def test_create_add_dedupe_and_order(self):
        p = self.store.create("Mix", [self.a])
        _, added = self.store.add(p["id"], [self.b, self.a, self.z])
        self.assertEqual(added, 2)
        self.assertEqual(self.store.get(p["id"])["paths"], [self.a, self.b, self.z])

    def test_reorder_and_remove_but_no_new_paths_through_update(self):
        p = self.store.create("Mix", [self.a, self.b, self.z])
        self.store.update(p["id"], paths=[self.z, self.a])
        self.assertEqual(self.store.get(p["id"])["paths"], [self.z, self.a])
        with self.assertRaises(fp.FilePlaylistError):
            self.store.update(p["id"], paths=[self.z, str(self.usb / "Other/x.mp3")])

    def test_modes_and_rename(self):
        p = self.store.create("Mix")
        self.store.update(p["id"], shuffle=True, loop=True, name="  Party  ")
        got = self.store.get(p["id"])
        self.assertEqual((got["shuffle"], got["loop"], got["name"]), (True, True, "Party"))

    def test_refuses_outside_media_non_audio_and_missing(self):
        p = self.store.create("Mix")
        for bad in (str(self.outside), str(self.usb / "notes.txt"), str(self.usb / "gone.mp3"), "relative.mp3"):
            with self.assertRaises(fp.FilePlaylistError, msg=bad):
                self.store.add(p["id"], [bad])

    def test_public_marks_missing_files(self):
        p = self.store.create("Mix", [self.a, self.b])
        Path(self.b).unlink()
        entries = next(x for x in self.store.public() if x["id"] == p["id"])["entries"]
        self.assertEqual([e["available"] for e in entries], [True, False])
        self.assertNotIn("paths", self.store.public()[0])

    def test_delete(self):
        p = self.store.create("Mix")
        self.assertTrue(self.store.delete(p["id"]))
        self.assertFalse(self.store.delete(p["id"]))
        self.assertIsNone(self.store.get(p["id"]))


class Search(Base):
    def setUp(self) -> None:
        super().setUp()
        for rel in ("Dance/Café_del_Mar-Sunset.flac", "Dance/sunset_boulevard.mp3", "Dance/Old/the_sunset.mp3",
                    "Rock/Sunset Strip.mp3"):
            p = self.usb / rel
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(b"x")
        files_svc.forget_index()
        self.addCleanup(files_svc.forget_index)

    def names(self, res):
        return [r["name"] for r in res["results"]]

    def test_normalise(self):
        self.assertEqual(files_svc.normalise("Café_del-Mar.FLAC"), "cafe del mar flac")

    def test_rank_prefix_then_word_start_then_anywhere(self):
        (self.usb / "Dance/xsunsetx.mp3").write_bytes(b"x")
        files_svc.forget_index()
        res = files_svc.search("usb", "Dance", "sunset")
        self.assertEqual(
            self.names(res),
            ["sunset_boulevard.mp3", "Café_del_Mar-Sunset.flac", "the_sunset.mp3", "xsunsetx.mp3"],
        )

    def test_every_word_accents_and_separators(self):
        res = files_svc.search("usb", "", "cafe sunset")
        self.assertEqual(self.names(res), ["Café_del_Mar-Sunset.flac"])
        self.assertEqual(res["results"][0]["folder"], "Dance")

    def test_scope_is_the_folder_and_below(self):
        self.assertEqual(self.names(files_svc.search("usb", "Rock", "sunset")), ["Sunset Strip.mp3"])
        res = files_svc.search("usb", "Dance", "the sunset")
        self.assertEqual([r["folder"] for r in res["results"]], ["Old"])

    def test_empty_query_and_escape(self):
        self.assertEqual(files_svc.search("usb", "", "  _ ")["results"], [])
        with self.assertRaises(ValueError):
            files_svc.search("usb", "../", "x")

    def test_caps_mark_the_index_partial(self):
        with mock.patch.object(files_svc, "INDEX_MAX", 3):
            files_svc.forget_index()
            res = files_svc.search("usb", "", "mp3")
        self.assertTrue(res["partial_index"])
        self.assertLessEqual(len(files_svc._index["usb"]["entries"]), 3)
        files_svc.forget_index()
        self.assertFalse(files_svc.search("usb", "", "mp3")["partial_index"])

    def test_index_refreshes_after_forget(self):
        self.assertEqual(files_svc.search("usb", "", "zebra")["total"], 0)
        (self.usb / "zebra.mp3").write_bytes(b"x")
        self.assertEqual(files_svc.search("usb", "", "zebra")["total"], 0)  # cached
        files_svc.forget_index("usb")
        self.assertEqual(files_svc.search("usb", "", "zebra")["total"], 1)


if __name__ == "__main__":
    unittest.main()
