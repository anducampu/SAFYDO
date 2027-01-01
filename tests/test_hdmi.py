"""HDMI: the screen's description, the mode it gets, config.txt, the sound route."""

import importlib.util
import struct
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import hdmi, wired

try:
    import PIL  # noqa: F401
except ImportError:
    PIL = None


def dtd(w, h, hb, vb, hz):
    clock = round((w + hb) * (h + vb) * hz / 10000)
    return struct.pack("<H", clock) + bytes([
        w & 255, hb & 255, (w >> 8) << 4 | hb >> 8, h & 255, vb & 255, (h >> 8) << 4 | vb >> 8,
    ]) + bytes(10)


def fix(block):
    return bytes(block[:127]) + bytes([-sum(block[:127]) % 256])


def edid(w=3840, h=2160, hb=560, vb=90, vics=(16, 4), audio=True, ext=True):
    base = bytearray(128)
    base[:8] = b"\x00\xff\xff\xff\xff\xff\xff\x00"
    base[54:72] = dtd(w, h, hb, vb, 60)
    base[72:90] = b"\0\0\0\xfc\0" + b"TEST SCREEN\n "
    base[126] = 1 if ext else 0
    out = fix(base)
    if ext:
        cea = bytearray(128)
        cea[:4] = bytes([2, 3, 4 + 1 + len(vics), 0x40 if audio else 0])
        cea[4] = 2 << 5 | len(vics)
        cea[5:5 + len(vics)] = bytes(vics)
        out += fix(cea)
    return out


class Edid(unittest.TestCase):
    def test_reads_name_size_modes_and_sound(self):
        s = hdmi.parse_edid(edid(vics=(144, 4)))  # 144 = 16, marked native
        self.assertEqual((s["name"], s["width"], s["height"], s["hz"]), ("TEST SCREEN", 3840, 2160, 60))
        self.assertEqual((s["vics"], s["audio"]), ([16, 4], True))

    def test_monitor_without_extension_has_no_sound(self):
        s = hdmi.parse_edid(edid(1280, 1024, 408, 42, ext=False))
        self.assertEqual((s["width"], s["audio"], s["vics"]), (1280, False, []))

    def test_junk(self):
        for data in (b"", b"\0" * 128, b"\xff" * 256, edid()[:200]):
            hdmi.parse_edid(data)

    def test_mailbox_words(self):
        block = edid()[:128]
        words = [168, 0x80000000, 0x30020, 136, 0x80000088, 0, 0, *struct.unpack("<32I", block)]
        text = " ".join(f"0x{w:08x}" for w in words)
        self.assertEqual(hdmi.mailbox_block(text), block)
        words[6] = 1
        self.assertIsNone(hdmi.mailbox_block(" ".join(f"0x{w:08x}" for w in words)))
        self.assertIsNone(hdmi.mailbox_block(""))

    def test_pin_from_the_device_tree(self):
        self.assertEqual(hdmi.hpd_line(b"A\0B\0HDMI_HPD_N\0"), 2)
        self.assertIsNone(hdmi.hpd_line(b"A\0B\0"))


class Mode(unittest.TestCase):
    def test_modes(self):
        big = hdmi.parse_edid(edid())
        self.assertEqual(hdmi.choose_mode("auto", big), (1920, 1080, 1, 16))
        self.assertEqual(hdmi.choose_mode("720p", big), (1280, 720, 1, 4))
        old = hdmi.parse_edid(edid(1280, 1024, 408, 42, ext=False))
        self.assertEqual(hdmi.choose_mode("auto", old), (1280, 1024, 2, 35))
        self.assertIsNone(hdmi.choose_mode("auto", {"width": 800, "height": 480}))
        self.assertIsNone(hdmi.choose_mode("auto", {}))

    def test_block_in_config_txt(self):
        text = "a=1\n# BEGIN SAFYDO OTHER\nx\n# END SAFYDO OTHER"
        lines = hdmi.boot_lines((1920, 1080, 1, 16), True)
        one = hdmi.with_block(text, lines)
        self.assertIn("hdmi_mode=16", one)
        self.assertEqual(hdmi.with_block(one, lines), one)
        self.assertEqual(one.count("BEGIN SAFYDO HDMI"), 1)
        self.assertEqual(hdmi.with_block(one, []), text + "\n")
        self.assertNotIn("hdmi_drive=2", hdmi.boot_lines(None, False))


class Service(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = {}
        self.ran = []
        self.pin = True
        self.playing = True
        self.boot = []
        for p in (
            mock.patch.object(wired, "RUN", self.dir),
            mock.patch.object(wired, "HDMI_SCREEN", self.dir / "hdmi_screen"),
            mock.patch.object(wired, "hdmi_card", lambda: None),
            mock.patch.object(hdmi, "plugged", lambda: self.pin),
            mock.patch.object(hdmi, "read_edid", lambda: self.edid),
            mock.patch.object(hdmi, "_run", lambda *c, **k: self.ran.append(c) or ""),
            mock.patch.object(hdmi, "write_boot", lambda lines: self.boot.append(lines) or True),
            mock.patch.object(hdmi, "read_boot", lambda: "\n".join(self.boot[-1]) if self.boot else ""),
            mock.patch.object(hdmi, "picture_size", lambda: (720, 480)),
            mock.patch("builtins.print"),
        ):
            p.start()
            self.addCleanup(p.stop)
        self.edid = edid()
        self.changed = []
        self.h = hdmi.Hdmi(self.cfg.get, self.cfg.__setitem__, lambda: self.changed.append(1), lambda: self.playing)

    def checks(self, n=3):
        for _ in range(n):
            self.h.check()

    def test_off_means_no_signal_and_no_boot_change(self):
        self.checks()
        self.assertTrue(self.h.state()["connected"])
        self.assertIn(("vcgencmd", "display_power", "0"), self.ran)
        self.assertNotIn(("vcgencmd", "display_power", "1"), self.ran)
        self.assertEqual(self.boot, [[]])
        self.assertEqual((self.dir / "hdmi_screen").read_text(), "audio")

    def test_a_backend_restart_leaves_the_screen_alone(self):
        self.cfg.update({"hdmi.picture": "true", "hdmi.sound": "true"})
        self.checks(5)
        self.assertNotIn(("vcgencmd", "display_power", "0"), self.ran)
        self.assertNotIn(("systemctl", "stop", hdmi.UNIT), self.ran)
        self.assertEqual(self.ran, [("vcgencmd", "display_power", "1"), ("systemctl", "start", hdmi.UNIT)])

    def test_a_slow_description_is_read_again(self):
        good = self.edid
        for bad in (b"", good[:128]):  # nothing, or without the block about sound
            self.edid, word = bad, self.dir / "hdmi_screen"
            self.h._known = False
            word.unlink(missing_ok=True)
            self.checks(4)
            self.assertFalse(word.exists())  # not "no sound" yet
            self.edid, self.h._edid_at = good, 0.0
            self.checks(1)
            self.assertEqual(word.read_text(), "audio")
            self.assertEqual(self.h._edid_tries, 0)

    def test_a_screen_without_a_description(self):
        self.edid = b""
        for _ in range(3 + hdmi.EDID_TRIES):
            self.h._edid_at = 0.0
            self.h.check()
        self.assertEqual((self.dir / "hdmi_screen").read_text(), "1")
        self.h.update({"picture": True})
        self.assertIn("hdmi_force_hotplug=1", self.boot[-1])
        self.assertTrue(self.h.restart_needed())
        self.h.update({"resolution": "720p"})
        self.assertIn("hdmi_mode=85", self.boot[-1])

    def test_a_size_without_a_mode_asks_once(self):
        self.edid = edid(1024, 600, 320, 35)
        self.checks()
        s = self.h.update({"picture": True})
        self.assertEqual((s["restart_needed"], s["wanted"]), (True, [1024, 600]))
        self.h._booted_with = hdmi.read_boot()  # restarted; the firmware chose otherwise
        self.assertFalse(self.h.restart_needed())

    def test_picture_then_unplugged(self):
        self.checks()
        s = self.h.update({"picture": True})
        self.assertTrue(s["restart_needed"])
        self.assertIn("hdmi_mode=16", self.boot[-1])
        self.assertEqual(self.ran[-1], ("systemctl", "start", hdmi.UNIT))
        self.pin = False
        self.checks(2)
        self.assertTrue(self.h.connected)  # one flicker is not an unplug
        self.checks(1)
        self.assertFalse(self.h.connected)
        self.assertIn(("systemctl", "stop", hdmi.UNIT), self.ran)
        self.assertEqual((self.dir / "hdmi_screen").read_text(), "0")

    def test_sleeps_when_nothing_plays_and_wakes(self):
        self.checks()
        self.h.update({"picture": True})
        self.playing = False
        self.h._played_at -= hdmi.SLEEP_S + 1
        self.h.check()
        self.assertEqual(self.ran[-2:], [("vcgencmd", "display_power", "0"), ("systemctl", "stop", hdmi.UNIT)])
        self.playing = True
        self.h.check()
        self.assertEqual(self.ran[-2:], [("vcgencmd", "display_power", "1"), ("systemctl", "start", hdmi.UNIT)])

    def test_sound_keeps_the_signal(self):
        self.checks()
        self.h.update({"sound": True})
        self.assertEqual(self.changed, [1])
        self.playing = False
        self.h._played_at -= hdmi.SLEEP_S + 1
        self.h.check()
        self.assertEqual(self.ran[-1], ("vcgencmd", "display_power", "1"))
        self.assertNotIn(("systemctl", "start", hdmi.UNIT), self.ran)

    def test_no_sound_to_a_screen_without_it(self):
        self.edid = edid(audio=False)
        self.checks()
        with self.assertRaises(ValueError):
            self.h.update({"sound": True})
        for bad in ({"picture": 1}, {"resolution": "4k"}, {"level_db": 6}, {"level_db": "nan"}, {"x": 1}):
            with self.assertRaises(ValueError):
                self.h.update(bad)


class OneFailure(unittest.TestCase):
    """The player restarted during a check: "Broken pipe" stayed on the page for good."""

    def test_shown_only_while_it_keeps_failing(self):
        h = hdmi.Hdmi({}.get, {}.__setitem__, lambda: None, lambda: False)
        shown = lambda: h.last_error or h._watch_error  # noqa: E731
        with mock.patch.object(h, "check", side_effect=BrokenPipeError(32, "Broken pipe")):
            h._watch()
            self.assertEqual(shown(), "")
            h._watch(), h._watch()
            self.assertIn("Broken pipe", shown())
        with mock.patch.object(h, "check"):
            h._watch()
        self.assertEqual(shown(), "")

    def test_a_restarting_player_is_gone_not_busy(self):
        from backend.services import mpv

        c = mpv.MpvClient(Path("/nonexistent"))
        with mock.patch.object(c, "_connect"), mock.patch.object(c, "_send"), \
             mock.patch.object(c, "_recv_reply", side_effect=ConnectionResetError):
            self.assertEqual(c.get_property_safe("path", "none"), "none")
        with mock.patch.object(c, "_connect"), mock.patch.object(c, "_send"), \
             mock.patch.object(c, "_recv_reply", side_effect=TimeoutError), self.assertRaises(TimeoutError):
            c.get_property_safe("path")


class Route(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.cfg = {"hdmi.sound": "true"}
        for p in (
            mock.patch.object(wired, "HDMI_SCREEN", self.dir / "hdmi_screen"),
            mock.patch.object(wired, "FMTX_MARK", self.dir / "none"),
            mock.patch.object(wired, "ASOUND", self.dir),
            mock.patch.object(wired, "loopback_ready", lambda: True),
        ):
            p.start()
            self.addCleanup(p.stop)
        card = self.dir / "card1"
        (card / "pcm0p").mkdir(parents=True)
        (card / "id").write_text("b1\n")
        (card / "pcm0p" / "info").write_text("card: 1\nid: bcm2835 HDMI 1\n")

    def test_alone_at_48_khz(self):
        (self.dir / "hdmi_screen").write_text("audio")
        names = wired.sinks(self.cfg.get)
        self.assertEqual(names, ["plughw:CARD=b1,DEV=0"])
        dev = wired.wired_device(names, self.cfg.get)
        self.assertEqual((wired.is_wired(dev), wired.forced_rate(dev)), (True, 48000))

    def test_next_to_the_codec_zero(self):
        (self.dir / "hdmi_screen").write_text("audio")
        self.cfg["codec_zero.line_out"] = "true"
        with mock.patch.object(wired, "codec_card", lambda: "Zero"):
            names = wired.sinks(self.cfg.get)
            self.assertEqual(len(names), 2)
            self.assertEqual(wired.wired_device(names, self.cfg.get), wired.WIRED_DEVICE)

    def test_not_without_screen_sound_or_the_switch(self):
        for word in ("0", "1"):
            (self.dir / "hdmi_screen").write_text(word)
            self.assertEqual(wired.sinks(self.cfg.get), [])
        (self.dir / "hdmi_screen").write_text("audio")
        self.cfg["hdmi.sound"] = "false"
        self.assertEqual(wired.sinks(self.cfg.get), [])


class CardList(Route):
    """The cards are read again when the list of cards changes, not every time."""

    def setUp(self):
        super().setUp()
        (self.dir / "cards").write_text(" 1 [b1 ]: bcm2835\n")
        self.now = 1000.0
        p = mock.patch.object(wired.time, "monotonic", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)
        card = self.dir / "card2"
        (card / "pcm0p").mkdir(parents=True)
        (card / "id").write_text("Audio\n")
        (card / "usbid").write_text("3302:3381\n")
        (card / "stream0").write_text("HIFI Audio at usb-1\n")

    def test_a_card_comes_and_goes(self):
        (self.dir / "cards").write_text(" 1 [b1 ]: bcm2835\n 2 [Audio ]: USB\n")
        self.assertEqual([c["id"] for c in wired.usb_cards()], ["Audio"])
        wired.usb_cards()[0]["id"] = "spoilt"  # a caller's own copy
        with mock.patch.object(wired, "_read", side_effect=wired._read) as read:
            self.assertEqual([c["id"] for c in wired.usb_cards()], ["Audio"])
            self.assertEqual(read.call_count, 1)
        (self.dir / "card2" / "usbid").unlink()
        (self.dir / "cards").write_text(" 1 [b1 ]: bcm2835\n")
        self.assertEqual(wired.usb_cards(), [])

    def test_a_card_that_was_not_complete_yet(self):
        (self.dir / "card2" / "id").unlink()
        self.assertEqual(wired.usb_cards(), [])
        (self.dir / "card2" / "id").write_text("Audio\n")
        self.now += wired.CARDS_TTL_S + 1
        self.assertEqual(len(wired.usb_cards()), 1)


class Delays(unittest.TestCase):
    """The screen's own delay: setting -> file -> the relay of the HDMI card only."""

    def setUp(self):
        spec = importlib.util.spec_from_file_location(
            "codec_tap", Path(__file__).resolve().parents[1] / "scripts" / "codec_tap.py")
        self.tap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tap)
        self.dir = Path(tempfile.mkdtemp())

    def test_setting_to_file(self):
        from backend.services import outputs

        cfg = {"outputs.hdmi_delay_ms": "205", "outputs.wired_delay_ms": 9000}
        o = outputs.Outputs.__new__(outputs.Outputs)
        o._cfg_get = cfg.get
        with mock.patch.object(outputs, "RUN", self.dir), \
             mock.patch.object(outputs, "TARGET_FILE", self.dir / "codec_tap.target"), \
             mock.patch.object(outputs, "HDMI_TARGET_FILE", self.dir / "codec_tap.hdmi_target"):
            o.write_target()
        self.assertEqual((self.dir / "codec_tap.hdmi_target").read_text(), "205\n")
        self.assertEqual((self.dir / "codec_tap.target").read_text(), "2000\n")
        self.assertEqual(outputs.Outputs.validate({"hdmi_delay_ms": 5}), {"hdmi_delay_ms": 5})
        with self.assertRaises(ValueError):
            outputs.Outputs.validate({"hdmi_delay_ms": 2001})

    def test_each_card_keeps_its_own(self):
        tap, rate = self.tap, 48000

        class Pcm:
            """A card that plays in real time."""
            def __init__(self, name, *_):
                self.name, self.held = name, 0

            def write(self, data, frame):
                n = min(len(data) // frame, rate // 10 - self.held)
                self.held += max(0, n)
                return max(0, n)

            def delay(self):
                return self.held

        files = {"target": "300", "hdmi_target": "250"}
        for name, text in files.items():
            (self.dir / name).write_text(text)
        with mock.patch.object(tap, "Pcm", Pcm), mock.patch.object(tap, "log"), \
             mock.patch.object(tap, "read_sinks", lambda: ["usb", "hdmi"]), \
             mock.patch.object(tap, "is_hdmi", lambda n: n == "hdmi"), \
             mock.patch.object(tap, "TARGET_FILE", str(self.dir / "target")), \
             mock.patch.object(tap, "HDMI_TARGET_FILE", str(self.dir / "hdmi_target")):
            sinks = tap.Sinks(rate, 2, 2, 4)
            def play(seconds, start):
                for i in range(int(seconds * 100)):
                    now = start + i / 100
                    if i % 100 == 0:
                        sinks.refresh(now)
                    sinks.feed(bytes(rate // 8 * 4) if i % 12.5 < 1 else b"", now)
                    for r in sinks.relays.values():
                        r.pcm.held = max(0, r.pcm.held - rate // 100)
            play(3, 0.0)
            now = {n: r.target_ms for n, r in sinks.relays.items()}
            self.assertEqual(now, {"usb": 300, "hdmi": 250})
            (self.dir / "hdmi_target").write_text("255")  # one step
            play(2, 3.0)
            self.assertEqual({n: r.target_ms for n, r in sinks.relays.items()}, {"usb": 300, "hdmi": 255})
            self.assertEqual(sinks.status()["sinks"]["hdmi"]["target_ms"], 255)
            hdmi, usb = sinks.relays["hdmi"], sinks.relays["usb"]
            hdmi._jump(-7)  # drifted apart: taken out again without a jump
            jumps = hdmi.stats["jumps"]
            play(14, 5.0)
            self.assertAlmostEqual(hdmi.latency_ms() - usb.latency_ms(), -45, delta=1.5)
            self.assertEqual(hdmi.stats["jumps"], jumps)
            (self.dir / "target").write_text("310")  # the leader moves, the screen doesn't
            play(3, 19.0)
            self.assertAlmostEqual(hdmi.latency_ms() - usb.latency_ms(), -55, delta=1.5)
            (self.dir / "hdmi_target").write_text("0")  # as soon as it can
            play(2, 22.0)
            self.assertEqual(sinks.relays["hdmi"].target_ms, sinks.relays["hdmi"].floor_ms)
            self.assertEqual(sinks.relays["usb"].target_ms, 310)


@unittest.skipIf(PIL is None, "Pillow is not installed")
class Picture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "hdmi_screen", Path(__file__).resolve().parents[1] / "scripts" / "hdmi_screen.py")
        cls.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.m)

    def test_16_bit_pixels(self):
        from PIL import Image

        im = Image.new("RGB", (4, 1))
        for i, c in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255), (18, 52, 86))):
            im.putpixel((i, 0), c)
        self.assertEqual(struct.unpack("<4H", self.m.pixels(im, 16)), (0xF800, 0x07E0, 0x001F, 18 >> 3 << 11 | 52 >> 2 << 5 | 86 >> 3))
        self.assertEqual(self.m.pixels(im, 32)[:3], bytes((0, 0, 255)))

    def test_fm_text_and_live_inputs(self):
        fm = {"player": {"mpv": {"idle": False}}, "radio": {"listening": True, "frequency_khz": 93500, "radio_text": "a"}}
        key = self.m.key_of(fm)
        fm["radio"]["radio_text"] = "b"
        self.assertNotEqual(self.m.key_of(fm), key)
        line_in = {"player": {"mpv": {"idle": False, "duration": 10, "position": 9}, "saved": {"source": "codec"}}}
        self.assertIsNone(self.m.lines_of(line_in)[2])
        line_in["player"]["saved"]["source"] = "usb"
        self.assertEqual(self.m.lines_of(line_in)[2], 0.9)

    def test_every_size_stays_inside(self):
        card = {"kind": "WEB RADIO", "head": "A station with a very long name " * 5, "chips": ["JAZZ", "MP3"]}
        status = {"player": {"mpv": {"title": "x" * 400, "idle": False, "duration": 10, "position": 5}}}
        for w, h in ((1920, 1080), (1280, 720), (1280, 1024), (800, 600), (720, 480), (640, 480)):
            def put(im, x, y, w=w, h=h):
                self.assertTrue(x >= 0 and y >= 0 and x + im.width <= w and y + im.height <= h)
            p = self.m.Painter(w, h, put)
            p.card(card, self.m.title_of(status), *self.m.look_of(status))
            self.m.draw(p, card, status)
            p.meter((1.0, 0.0), 0.1)
            p.card({"idle": True}, "", "")
            self.m.draw(p, {"idle": True, "foot": "http://x.local"}, status)

    def test_a_huge_picture_is_refused_before_decoding(self):
        import io
        from PIL import Image

        d = Path(tempfile.mkdtemp())
        Image.new("L", (2100, 2100)).save(d / "big.png")
        Image.new("RGB", (64, 64), (9, 9, 9)).save(d / "ok.png")
        raw = io.BytesIO()
        Image.new("L", (2100, 2100)).save(raw, "PNG")
        png = raw.getvalue()  # an ICO that claims 16x16 and holds the big one
        (d / "trap.ico").write_bytes(struct.pack("<3H4B2H2I", 0, 1, 1, 16, 16, 0, 0, 1, 32, len(png), 22) + png)
        for name in ("big.png", "trap.ico"):
            with self.assertRaises((Image.DecompressionBombWarning, Image.DecompressionBombError)):
                self.m.open_picture(str(d / name))
        self.assertEqual(self.m.open_picture(str(d / "ok.png")).size, (64, 64))
        with mock.patch.object(self.m, "LOGOS", str(d)):
            self.assertIsNone(self.m.Painter(640, 480, None).art({"logo": "trap.ico"}, 100))

    def test_address_instead_of_a_title(self):
        status = {"player": {"mpv": {"title": "stream.mp3", "path": "https://x.example/a/stream.mp3?t=1"}}}
        self.assertEqual(self.m.title_of(status), "")


if __name__ == "__main__":
    unittest.main()
