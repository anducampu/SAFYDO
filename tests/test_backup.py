"""Backup and restore: what goes out, what is let in, and the way back.

Run from the repo root: python3 -m unittest tests.test_backup
"""

from __future__ import annotations

import hashlib
import io
import json
import struct
import tempfile
import unittest
import zipfile
import zlib
from pathlib import Path
from unittest import mock

from backend.services import backup as bk
from backend.services import station_lookup
from backend.services.player import PlayerService


def png() -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    rows = b"".join(b"\0" + b"\x80\x20\x20" * 64 for _ in range(64))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 64, 64, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b""))


LOGO = f"{hashlib.sha1(png()).hexdigest()[:16]}.png"
TREE = {
    "hostname": "one", "audio": {"volume": 30, "eq_enabled": False, "rewind_minutes": 10, "mpv_socket": "/run/x"},
    "recording": {"format": "original", "max_minutes": 240}, "ui": {"panel_order": "radio,stations"},
    "codec_zero": {"line_out": False, "mic_db": 24}, "usb_audio": {"device": "3302:3381", "level_db": -60},
    "sources": {"jamendo": {"enabled": False, "client_id": "KEY-SECRET"}}, "fmtx": {"ppm": 3, "on_boot": False},
    "bluetooth": {"primary_mac": "AA:BB:CC:DD:EE:FF", "autoconnect_strategy": "strongest"},
    "auth": {"enabled": True}, "station_sync": {"enabled": True, "host": "192.168.2.50"},
}
LINK = {"id": "abc123", "url": "https://www.youtube.com/watch?v=x", "title": "Mix"}


class Box:
    def __init__(self, test: unittest.TestCase, host: str = "one", tree: dict | None = None) -> None:
        tmp = tempfile.TemporaryDirectory()
        test.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        self.state, self.config, self.host = root / "state", root / "config", host
        self.logos = self.state / "logos"
        self.logos.mkdir(parents=True)
        self.config.mkdir()
        self.tree = json.loads(json.dumps(tree or TREE))
        (self.config / "streams.json").write_text('{"streams": []}')
        (self.config / "eq_presets.json").write_text(
            json.dumps({"presets": {"custom": {"name": "Custom", "bands": [1, 2, 3, 4, 5]}}, "active_preset": "custom"}))
        self.player = PlayerService(root, self.state, root / "mpv.sock", self.get, self.set)
        self.svc = bk.Backup(self.player, self.state, lambda: self.tree, self.set, lambda: self.host)

    def get(self, key):
        node = self.tree
        for part in key.split("."):
            node = node.get(part) if isinstance(node, dict) else None
        return node

    def set(self, key, value):
        *way, last = key.split(".")
        node = self.tree
        for part in way:
            node = node.setdefault(part, {})
        node[last] = value

    def write(self, name, data):
        path = self.state / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data))

    def read(self, name):
        return json.loads((self.state / name).read_text())

    def use(self):
        return mock.patch.object(station_lookup, "LOGO_DIR", self.logos)

    def check(self, data: bytes) -> dict:
        path = self.svc.new_upload()
        path.write_bytes(data)
        return self.svc.check(path)

    def restore(self, data: bytes, groups=None) -> dict:
        got = self.check(data)
        self.svc.restore(got["token"], groups or [g["id"] for g in got["groups"] if g["selected"]])
        self.svc.apply_pending()
        return self.svc.status()["last"]


def crafted(**parts) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("manifest.json", json.dumps({"app": "safydo", "format": 1, "host": "one", "created": 1}))
        for name, data in parts.items():
            z.writestr(f"{name}.json", json.dumps(data))
    return out.getvalue()


class BackupTest(unittest.TestCase):
    def setUp(self) -> None:
        p = mock.patch.object(bk.timers, "zone_name", lambda: "Europe/Bucharest")
        p.start()
        self.addCleanup(p.stop)

    def full(self) -> Box:
        a = Box(self)
        (a.logos / LOGO).write_bytes(png())
        with a.use():
            a.player.replace_streams([
                {"id": "x", "name": "X", "url": "http://x.example/s", "favorite": True, "logo": LOGO, "color": "#102030"},
                {"id": "y", "name": "Y", "url": "http://y.example/s", "disabled": True}])
        a.write("links.json", [LINK])
        a.write("link_playlists.json", [{"id": "p1", "name": "P", "link_ids": ["abc123"], "shuffle": True}])
        a.write("file_playlists.json", [{"id": "f1", "name": "F", "paths": ["/media/net/nas/a b.mp3"], "loop": True}])
        a.write("network_drives.json", [{"id": "nas", "label": "NAS", "type": "smb", "host": "10.1.1.5", "share": "m", "username": "u", "options": "vers=3.0,password=OPT-SECRET"}])
        a.write("radio_presets.json", [{"name": "R", "frequency_khz": 93500}])
        a.write("radio_mono.json", [93500])
        a.write("alarms.json", {"alarms": [{"id": "a1", "time": "07:30", "days": [0], "source": {"type": "station", "id": "x", "name": "X"}}]})
        a.write("schedules.json", {"schedules": [{"id": "s1", "time": "20:00", "days": [4], "minutes": 60, "source": {"type": "radio", "frequency_khz": 93500}}]})
        a.write("loudness.json", {"stations": {"http://x.example/s": {"lufs": [-9.0], "peak": -1.0, "at": 5}}})
        a.write("mqtt/settings.json", {"enabled": True, "host": "10.1.1.6", "port": 1883, "username": "me", "password": "MQTT-SECRET"})
        a.write("smb-creds/nas", "password=SMB-SECRET")
        a.write("cookies/vimeo.txt", "COOKIE-SECRET")
        a.tree["audio"]["eq_enabled"] = True
        return a

    def test_round_trip_to_an_empty_box(self) -> None:
        a = self.full()
        with a.use():
            data = a.svc.build()
        b = Box(self)
        b.tree["audio"].update(volume=11)
        with b.use():
            last = b.restore(data)
            self.assertIsNone(last["error"])
            self.assertEqual(b.player.list_streams(include_disabled=True), a.player.list_streams(include_disabled=True))
        self.assertEqual((b.logos / LOGO).read_bytes(), png())
        self.assertEqual(b.read("links.json")[0]["url"], LINK["url"])
        self.assertEqual(b.read("link_playlists.json")[0]["link_ids"], ["abc123"])
        self.assertEqual(b.read("file_playlists.json")[0]["paths"], ["/media/net/nas/a b.mp3"])
        self.assertEqual(b.read("radio_presets.json"), [{"name": "R", "frequency_khz": 93500}])
        self.assertEqual(b.read("radio_mono.json"), [93500])
        self.assertEqual(b.read("alarms.json")["alarms"][0]["source"]["id"], "x")
        self.assertEqual(b.read("schedules.json")["schedules"][0]["minutes"], 60)
        self.assertEqual(b.read("loudness.json")["stations"]["http://x.example/s"]["lufs"], [-9.0])
        self.assertEqual(b.player.eq.active_preset()["bands"], [1, 2, 3, 4, 5])
        self.assertEqual(b.get("audio.eq_enabled"), "true")
        self.assertEqual(b.get("audio.volume"), 11)
        self.assertEqual(b.read("mqtt/settings.json")["password"], "")
        self.assertEqual(len(last["notes"]), 2)  # the drive's password and MQTT's

    def test_no_secret_in_the_file(self) -> None:
        a = self.full()
        with a.use(), zipfile.ZipFile(io.BytesIO(a.svc.build())) as z:
            everything = b"".join(z.read(n) for n in z.namelist())
        self.assertIn(b"vers=3.0", everything)
        for word in (b"SECRET", b"AA:BB", b"password", b"mpv_socket"):
            self.assertNotIn(word, everything)

    def test_mqtt_from_a_file(self) -> None:
        a = self.full()
        here = {"enabled": True, "host": "10.1.1.6", "port": 8883, "username": "me", "security": "tls", "password": "P",
                "commands": {"api": False, "system": True}}
        same = {k: v for k, v in here.items() if k != "password"}
        for change, password in (({}, "P"), ({"security": "none"}, ""), ({"security": "tls_insecure"}, ""),
                                 ({"transport": "websockets"}, ""), ({"host": "10.9.9.9"}, "")):
            a.write("mqtt/settings.json", here)
            with a.use():
                last = a.restore(crafted(mqtt={**same, **change, "commands": {"api": True, "system": True}}), ["mqtt"])
            got = a.read("mqtt/settings.json")
            self.assertEqual(got["password"], password)
            self.assertEqual((got["commands"]["api"], got["commands"]["system"]), (False, bool(password)))
            self.assertEqual(len(last["notes"]), 1 if password else 3)
        a.write("mqtt/settings.json", {**here, "commands": {"api": True}})
        with a.use():
            a.restore(crafted(mqtt=same), ["mqtt"])
            a.svc.undo()
            a.svc.apply_pending()
        self.assertTrue(a.read("mqtt/settings.json")["commands"]["api"])

    def test_undo_and_again(self) -> None:
        a = self.full()
        with a.use():
            before = a.player.list_streams(include_disabled=True)
            a.restore(crafted(streams=[{"name": "New", "url": "http://n.example/"}], links=[], mqtt={"host": "10.9.9.9"}))
            self.assertEqual(len(a.player.list_streams()), 1)
            self.assertEqual(a.read("links.json")[0]["id"], "abc123")  # empty: not ticked by itself
            self.assertEqual(a.read("mqtt/settings.json")["password"], "")  # typed for the other broker
            self.assertFalse((a.logos / LOGO).exists())
            a.svc.undo()
            a.svc.apply_pending()
            self.assertEqual(a.player.list_streams(include_disabled=True), before)
            self.assertTrue((a.logos / LOGO).exists())
            self.assertEqual(a.read("mqtt/settings.json")["password"], "MQTT-SECRET")
            self.assertTrue(a.svc.status()["undo"]["redo"])
            a.svc.undo()
            a.svc.apply_pending()
            self.assertEqual([s["name"] for s in a.player.list_streams()], ["New"])

    def test_undo_survives_a_full_card(self) -> None:
        a = self.full()
        with a.use():
            a.restore(crafted(streams=[{"name": "New", "url": "http://n.example/"}]))
            with mock.patch.object(bk.os, "fsync", side_effect=OSError(28, "No space left on device")), self.assertRaises(OSError):
                a.svc.undo()
            self.assertTrue(a.svc.status()["undo"])
            a.svc.undo()
            a.svc.apply_pending()
            self.assertNotEqual([s["name"] for s in a.player.list_streams()], ["New"])

    def test_only_what_was_ticked(self) -> None:
        a = self.full()
        with a.use():
            a.restore(crafted(streams=[], links=[]), ["links"])
            self.assertEqual(a.read("links.json"), [])
            self.assertEqual(len(a.player.list_streams(include_disabled=True)), 2)

    def test_another_box_keeps_its_own_setup(self) -> None:
        a, b = self.full(), Box(self, "two")
        with a.use():
            data = a.svc.build()
        with b.use():
            ticked = {g["id"]: g["selected"] for g in b.check(data)["groups"]}
        self.assertFalse(ticked["hardware"])
        self.assertTrue(ticked["stations"] and ticked["settings"])

    def test_settings_that_must_not_come_in(self) -> None:
        a = Box(self)
        sent = {
            "audio.mpv_socket": "/tmp/evil", "audio.volume": 100, "auth.enabled": False, "hostname": "x",
            "paths.state_dir": "/", "bluetooth.primary_mac": "11:22:33:44:55:66", "codec_zero.line_out": True,
            "fmtx.on_boot": True, "outputs.wired_volume": 100, "network.ethernet_priority": True, "nope.x": 1,
            "recording.format": "exe", "recording.max_minutes": "nan", "bluetooth.autoconnect_strategy": "$(reboot)",
            "ui.panel_order": "a\nb: c", "station_sync.host": "h/../x", "usb_audio.device": "x,y",
            "audio.rewind_minutes": 9999, "codec_zero.mic_db": 12, "fmtx.ppm": "auto",
        }
        before = json.loads(json.dumps(a.tree))
        with a.use():
            self.assertIsNone(a.restore(crafted(settings=sent), ["settings", "hardware"])["error"])
        before["audio"]["rewind_minutes"] = "120"
        before["codec_zero"]["mic_db"] = "12"
        before["fmtx"]["ppm"] = "auto"
        self.assertEqual(a.tree, before)

    def test_bad_entries_are_left_out_and_counted(self) -> None:
        a = Box(self)
        data = crafted(
            streams=[{"name": "ok", "url": "http://ok.example/"}, {"name": "no", "url": "file:///etc/passwd"}, 7],
            links=[LINK, {**LINK, "url": "http://192.168.2.50/"}, {**LINK, "url": "--exec=x"}, {**LINK, "id": "../x"}],
            file_playlists=[{"id": "f", "name": "F", "paths": ["/etc/a.mp3", "/media/net/../../etc/a.mp3", "/media/net/n/ok.mp3", "/media/net/n/x.sh"]}],
            network_drives=[
                {"id": "../../etc", "type": "nfs", "host": "h", "share": "s"},
                {"id": "ok", "type": "nfs", "host": "h", "share": "s", "options": "suid,vers=4.2,exec,bind"}],
            alarms=[{"id": "a", "time": "25:00", "source": {"type": "chime"}}],
        )
        with a.use():
            refused = {g["id"]: g["refused"] for g in a.check(data)["groups"]}
            self.assertEqual(refused, {"stations": 2, "links": 3, "files": 1, "utilities": 1})
            a.restore(data, ["stations", "links", "files"])
            self.assertEqual(len(a.player.list_streams()), 1)
        self.assertEqual(a.read("file_playlists.json")[0]["paths"], ["/media/net/n/ok.mp3"])
        self.assertEqual([d["options"] for d in a.read("network_drives.json")], ["vers=4.2"])

    def test_files_that_are_no_backup(self) -> None:
        a = Box(self)
        newer = io.BytesIO()
        with zipfile.ZipFile(newer, "w") as z:
            z.writestr("manifest.json", '{"app": "safydo", "format": 99}')
        bomb = io.BytesIO()
        with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", '{"app": "safydo", "format": 1}')
            z.writestr("links.json", b" " * (bk.MAX_JSON + 1))
        for data in (b"", b"hello", b"PK\x03\x04junk", newer.getvalue(), bomb.getvalue(), crafted(links={"a": 1}),
                     crafted(streams="x"), crafted()[:-30]):
            with self.assertRaises(bk.BackupError):
                a.check(data)
        with self.assertRaises(bk.BackupError):
            a.svc.restore("0" * 64, ["links"])

    def test_a_restore_that_keeps_failing_is_given_up(self) -> None:
        a = Box(self)
        with a.use():
            a.svc.restore(a.check(crafted(links=[LINK]))["token"], ["links"])
            with mock.patch.object(a.svc, "_apply", side_effect=SystemExit):  # as a crash would
                for _ in range(bk.MAX_TRIES):
                    with self.assertRaises(SystemExit):
                        a.svc.apply_pending()
            a.svc.apply_pending()
        s = a.svc.status()
        self.assertFalse(s["pending"])
        self.assertTrue(s["last"]["error"])

    def test_an_undo_that_could_not_start_can_be_tried_again(self) -> None:
        a = Box(self)
        with a.use():
            a.restore(crafted(links=[LINK]), ["links"])
            before = a.svc.status()["undo"]
            a.svc.undo()
            a.svc.cancel()
            self.assertEqual(a.svc.status()["undo"], before)
            a.svc.undo()
            a.svc.apply_pending()
            self.assertEqual(a.read("links.json"), [])

    def test_undo_while_the_sound_is_still_starting(self) -> None:
        a = Box(self)
        with a.use():
            for playing in (True, False):
                a.svc.restore(a.check(crafted(links=[LINK]))["token"], ["links"], playing)
                a.svc.apply_pending()
                self.assertEqual(a.svc.sound_coming_back(), playing)
            a.svc.undo(True)
            a.svc.apply_pending()
            with mock.patch.object(bk.time, "time", lambda: a.svc.status()["last"]["at"] + bk.SETTLE_S + 1):
                self.assertFalse(a.svc.sound_coming_back())

    def test_power_cut_on_the_way(self) -> None:
        a = Box(self)
        with a.use():
            a.svc.restore(a.check(crafted(links=[LINK], radio_mono=[93500]))["token"], ["links", "radio"])
            real = bk._write

            def cut(path, data, mode=0o644):
                if path.name == "radio_mono.json":
                    raise SystemExit
                real(path, data, mode)

            with mock.patch.object(bk, "_write", cut), self.assertRaises(SystemExit):
                a.svc.apply_pending()
            a.svc.apply_pending()
        self.assertEqual(a.read("radio_mono.json"), [93500])
        self.assertIsNone(a.svc.status()["last"]["error"])

    def test_a_wrong_logo_is_not_stored(self) -> None:
        a, out = Box(self), io.BytesIO()
        with zipfile.ZipFile(out, "w") as z:
            z.writestr("manifest.json", '{"app": "safydo", "format": 1, "host": "one"}')
            z.writestr("streams.json", json.dumps([{"name": "X", "url": "http://x.example/", "logo": "0" * 16 + ".png"}]))
            z.writestr("logos/" + "0" * 16 + ".png", png())
            z.writestr("logos/../../evil", b"x")
        with a.use():
            self.assertIsNone(a.restore(out.getvalue())["error"])
        self.assertEqual(list(a.logos.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
