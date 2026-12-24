"""LCD plate: detection that only reads, the display's protocol, keys, text,
and where Left and Right lead.

Run from the repo root: python3 -m unittest tests.test_lcdplate
"""

from __future__ import annotations

import os
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest import mock

from backend.services import gpio_boards as gb
from backend.services import lcd_media, lcdplate as lp

FRESH = bytes((0xFF, 0xFF)) + bytes(20)
OURS = bytes((0x1F, 0x00)) + bytes(10) + bytes((0x1F, 0x00, 0, 0, 0, 0, 0x1F, 0x01, 0xC0, 0x01))


class Detect(unittest.TestCase):
    def test_wherever_the_pointer_stands(self) -> None:
        for regs in (FRESH, OURS):
            self.assertEqual(len(regs), lp.REGISTERS)
            for turn in range(lp.REGISTERS):
                self.assertTrue(lp.is_expander(regs[turn:] + regs[:turn]), turn)

    def test_others_at_that_address(self) -> None:
        for raw in (b"", b"\xff" * 22, bytes(22), b"\x5a" * 22, bytes(range(22)), b"\xff\x00" * 11, FRESH[:10]):
            self.assertFalse(lp.is_expander(raw), raw)

    def test_could_not_ask(self) -> None:
        with mock.patch.object(lp, "i2c_kernel_bus_present", return_value=True):
            with mock.patch.object(lp, "_kernel_read", side_effect=OSError):
                self.assertIsNone(lp.probe())
            with mock.patch.object(lp, "_kernel_read", return_value=b""):
                self.assertIs(lp.probe(), False)
            with mock.patch.object(lp, "_kernel_read", return_value=OURS):
                self.assertIs(lp.probe(), True)


class FakeBus:
    """An MCP23017 with an HD44780 behind it, down to the four-bit transfers."""

    def __init__(self) -> None:
        self.regs = bytearray(FRESH)
        self.keys = 0
        self.writes = 0
        self.four_bit = False
        self.high: int | None = None
        self.reading: int | None = None
        self.ram = bytearray(b"?" * 0x80)
        self.cg = bytearray(64)
        self.at, self.in_cg = 0, False
        self.closed = False

    def write(self, reg: int, value: int) -> None:
        self.writes += 1
        old = self.regs[reg]
        self.regs[reg] = value
        if reg == lp.OLATB:
            assert not (value & lp.RW and self.regs[lp.IODIRB] & 0x1E != 0x1E and value & lp.E), "bus fight"
            if value & lp.RW:
                if value & lp.E and not old & lp.E:
                    byte = self.ram[self.at]
                    self.reading = byte >> 4 if self.high is None else byte & 15
                    if self.high is None:
                        self.high = 0
                    else:
                        self.high, self.at = None, self.at + 1
            elif old & lp.E and not value & lp.E:  # taken on the falling edge
                self.nibble(sum(1 << i for i in range(4) if old >> (4 - i) & 1), bool(old & lp.RS))

    def read(self, reg: int) -> int:
        if reg == lp.GPIOA:
            return 0xE0 | (~self.keys & 0x1F)
        if reg == lp.GPIOB:
            return sum(1 << (4 - i) for i in range(4) if self.reading >> i & 1)
        return self.regs[reg]

    def nibble(self, n: int, data: bool) -> None:
        if not self.four_bit:
            self.four_bit = n == 2
            return
        if self.high is None:
            self.high = n
            return
        byte, self.high = self.high << 4 | n, None
        if data:
            (self.cg if self.in_cg else self.ram)[self.at] = byte
            self.at += 1
        elif byte & 0x80:
            self.at, self.in_cg = byte & 0x7F, False
        elif byte & 0x40:
            self.at, self.in_cg = byte & 0x3F, True
        elif byte == 1:
            self.ram[:], self.at, self.in_cg = b" " * 0x80, 0, False

    def rows(self) -> list[bytes]:
        return [bytes(self.ram[a:a + 16]) for a in (0, 0x40)]

    def close(self) -> None:
        self.closed = True


class PlateTest(unittest.TestCase):
    def setUp(self) -> None:
        with mock.patch.object(lp.time, "sleep"):
            self.bus = FakeBus()
            self.plate = lp.Plate(self.bus)

    def test_starts_clean_and_hears_the_display(self) -> None:
        self.assertIs(self.plate.display_answers, True)
        self.assertEqual(self.bus.rows(), [b" " * 16] * 2)
        self.assertEqual((self.bus.regs[lp.IODIRA], self.bus.regs[lp.IODIRB], self.bus.regs[lp.GPPUA]), (0x1F, 0, 0x1F))
        self.assertTrue(self.plate.alive())
        self.assertEqual(self.bus.cg[8], 0x10)  # one column of five

    def test_only_what_changed_is_sent(self) -> None:
        self.plate.show(["Antenne Karnten", "Song"])
        self.assertEqual(self.bus.rows(), [b"Antenne Karnten ", b"Song" + b" " * 12])
        before = self.bus.writes
        self.plate.show(["Antenne Karnten", "Song"])
        self.assertEqual(self.bus.writes, before)
        self.plate.show(["Antenne Karnten", "Sang"])
        self.assertEqual(self.bus.writes - before, 8)  # one address, one letter
        self.assertEqual(self.bus.rows()[1][:4], b"Sang")
        self.assertEqual(self.plate.read_back(1, 0, 4), b"Sang")

    def test_chinese_plate_light(self) -> None:
        a = lambda: self.bus.regs[lp.OLATA] & 0xE0  # noqa: E731
        self.plate.light(True, (0, 0, 0))
        self.assertEqual((a(), self.bus.regs[lp.OLATB] & 1), (0xC0, 1))
        self.plate.light(False, (1, 0, 0))
        self.assertEqual(a(), 0xA0)
        self.plate.light(False, (0, 0, 1))  # blue is GPA7, green GPB0
        self.assertEqual((a(), self.bus.regs[lp.OLATB] & 1), (0x60, 1))
        self.plate.light(False, (0, 1, 0))
        self.assertEqual((a(), self.bus.regs[lp.OLATB] & 1), (0xE0, 0))
        self.plate.show(["x", ""])  # writing keeps the green LED as it is
        self.assertEqual(self.bus.regs[lp.OLATB] & 1, 0)

    def test_adafruit_plate_light(self) -> None:
        self.plate.plate = "rgb"
        self.plate.light(True, (0, 0, 0))  # no colour to show: white
        self.assertEqual((self.bus.regs[lp.OLATA] & 0xC0, self.bus.regs[lp.OLATB] & 1), (0, 0))
        self.plate.light(True, (0, 1, 0))  # green is GPA7 there
        self.assertEqual((self.bus.regs[lp.OLATA] & 0xC0, self.bus.regs[lp.OLATB] & 1), (0x40, 1))
        self.plate.light(False, (1, 0, 0))
        self.assertEqual((self.bus.regs[lp.OLATA] & 0xC0, self.bus.regs[lp.OLATB] & 1), (0xC0, 1))

    def test_left_dark(self) -> None:
        self.plate.light(True, (1, 1, 1))
        self.plate.show(["a", "b"])
        with mock.patch.object(lp.time, "sleep"):
            self.plate.close()
        self.assertEqual((self.bus.rows(), self.bus.regs[lp.OLATA], self.bus.closed), ([b" " * 16] * 2, 0xE0, True))

    def test_power_loss_is_seen(self) -> None:
        self.bus.regs[:] = FRESH
        self.assertFalse(self.plate.alive())


SELECT, RIGHT, DOWN, UP, LEFT = (1 << i for i in range(5))


class KeysTest(unittest.TestCase):
    def play(self, *steps, first=0, double=True):
        keys, out = lp.Keys(first), []
        for at, bits in steps:
            out += [(at, e) for e in keys.feed(bits, at, double)]
        return out

    def test_volume_repeats_while_held(self) -> None:
        got = self.play(*((t / 10, UP) for t in range(11)), (1.2, 0))
        self.assertEqual([t for t, _ in got], [0.0, 0.5, 0.7, 0.9])

    def test_left_and_right_do_not(self) -> None:
        self.assertEqual(self.play(*((t / 10, RIGHT) for t in range(30))), [(0.0, "right")])

    def test_select(self) -> None:
        self.assertEqual(self.play((0, SELECT), (0.1, 0), (0.3, 0), (0.5, 0)), [(0.5, "select_single")])
        self.assertEqual(self.play((0, SELECT), (0.1, 0), double=False), [(0.1, "select_single")])
        self.assertEqual(self.play((0, SELECT), (0.1, 0), (0.3, SELECT), (0.4, 0), (1, 0), (2, 0)), [(0.4, "select_double")])
        self.assertEqual(self.play((0, SELECT), (0.9, SELECT), (1.5, SELECT), (1.6, 0), (3, 0)), [(0.9, "select_long")])

    def test_stuck_or_impossible(self) -> None:
        self.assertEqual(self.play((0, UP), (5, UP), first=UP), [])
        self.assertEqual(self.play((0, UP), (1, 0), (2, UP), first=UP), [(2, "up")])
        self.assertEqual(self.play((0, 0x1F), (0.1, 0)), [])


class Text(unittest.TestCase):
    def test_plain(self) -> None:
        for given, want in (("Ștefan Hrușcă – „Colindă”", 'Stefan Hrusca - "Colinda"'), ("a\\b~c", "a/b-c"),
                            ("Straße  Æon", "Strasse AEon"), ("Кино", "????"), (None, ""), ("été…", "ete...")):
            self.assertEqual(lp.plain(given), want)
        self.assertTrue(all(" " <= c <= "}" for c in lp.plain("".join(map(chr, range(1, 0x3000))))))

    def test_bar(self) -> None:
        self.assertEqual((lp.bar(0), lp.bar(100)), (" " * 16, lp.FULL * 16))
        self.assertEqual(lp.bar(50), (lp.FULL * 8).ljust(16))
        self.assertTrue(all(len(lp.bar(v)) == 16 for v in range(101)))

    def test_scroll_shows_everything_and_starts_over(self) -> None:
        screen, text = lp.Screen(), "A title that is longer than the glass"
        seen = [screen.lines({"line1": text}, t / 5)[0] for t in range(200)]
        self.assertTrue(all(len(s) == 16 for s in seen))
        self.assertEqual(seen[0], text[:16])
        self.assertIn(text[-16:], seen)
        self.assertEqual(screen.lines({"line1": "Short"}, 99)[0], "Short".ljust(16))

    def test_notice_and_pages(self) -> None:
        screen, view = lp.Screen(), {"line1": "Radio", "line2": "Song"}
        screen.notice("Volume 50 %", lp.bar(50), 10)
        self.assertEqual(screen.lines(view, 11)[1], lp.bar(50))
        self.assertEqual(screen.lines(view, 12.1)[0].strip(), "Radio")
        screen.pages([("a", ""), ("b", "")], 20)
        self.assertEqual([screen.lines(view, t)[0].strip() for t in (21, 25, 29)], ["a", "b", "Radio"])


class ServiceTest(unittest.TestCase):
    def service(self, cfg=None, **kw):
        self.cfg = cfg if cfg is not None else {}
        kw = {"view": lambda: {"state": "playing", "line1": "Radio", "line2": "Song", "volume": 40},
              "act": lambda a: None, "target": lambda n: None, "levels": lambda: [0.0], **kw}
        return lp.LcdPlateService(self.cfg.get, self.cfg.__setitem__, **kw)

    def test_settings(self) -> None:
        s = self.service({"lcdplate.led": "nonsense", "lcdplate.backlight": "10s"})
        self.assertEqual((s.settings()["led"], s.settings()["backlight"]), ("status", "10s"))
        for bad in ({"led": "x"}, {"enabled": "true"}, {"backlight": 10}, {"backlight": ["10s"]}, {"plate": "rgb", "led": "x"}):
            with self.assertRaises(ValueError):
                s.update(bad)
        self.assertNotIn("lcdplate.plate", self.cfg)  # nothing of a bad request is kept
        s.update({"select_long": "mute"})
        self.assertEqual(self.cfg["lcdplate.select_long"], "mute")

    def test_template_matches_the_defaults(self) -> None:
        import yaml

        with open("config/player.yaml") as fh:
            section = yaml.safe_load(fh)["lcdplate"]
        self.assertEqual(section, {"enabled": False, **lp.DEFAULTS})

    def test_gone_is_switched_off(self) -> None:
        s = self.service({"lcdplate.enabled": "true"})
        with mock.patch.object(lp, "probe", return_value=False), mock.patch.object(lp.time, "sleep"), \
             mock.patch.object(lp.ledmatrix, "set_boot_block") as block:
            s.detect(True)
            self.assertEqual(s.retire_missing(), "lcdplate")
            block.assert_called_once_with(False, name="LCDPLATE")
        self.assertEqual(self.cfg["lcdplate.enabled"], "false")

    def test_header_not_clear_asks_nothing(self) -> None:
        with mock.patch.object(lp, "probe", side_effect=AssertionError):
            self.assertIsNone(self.service().detect(False))

    def wait(self, check, seconds=5.0) -> None:
        end = time.monotonic() + seconds
        while not check():
            self.assertLess(time.monotonic(), end, "too slow")
            time.sleep(0.01)

    def test_whole_plate(self) -> None:
        """Keys to actions, text to glass, dark at the end, on the fake chips."""
        bus, did, played = FakeBus(), [], []
        s = self.service(
            {"lcdplate.enabled": "true"}, act=lambda a: did.append(a),
            target=lambda n: (f"Station {n}", lambda: played.append(n)),
        )
        s.SETTLE_S = 0.25
        with mock.patch.object(lp, "I2cDev", return_value=bus):
            s.start()
            self.wait(lambda: bus.rows()[0].startswith(b"Radio"))
            self.assertEqual((bus.regs[lp.OLATA], bus.regs[lp.OLATB] & 1), (0xC0, 0))  # lit, green: playing

            def press(key):
                bus.keys = key
                time.sleep(0.1)
                bus.keys = 0
                time.sleep(0.1)

            press(UP)
            self.wait(lambda: did == ["volume_up"])
            press(RIGHT)
            press(RIGHT)
            self.wait(lambda: bus.rows()[0].startswith(b">> Station 2"))
            self.wait(lambda: played == [2])  # only where it stopped
            press(SELECT)
            self.wait(lambda: did[-1] == "play_pause")
            s.stop()
        self.assertEqual((bus.rows(), bus.regs[lp.OLATA], s.running), ([b" " * 16] * 2, 0xE0, False))

    def test_a_slow_select_leaves_the_keys_alone(self) -> None:
        go, did = threading.Event(), []

        def act(action):
            did.append(action)
            if action == "play_pause":
                go.wait(5)
                raise RuntimeError("Bluetooth not connected (AA:BB): [bt_connect.sh] Connect attempt 1/3")

        s = self.service(act=act)
        threading.Thread(target=s._work, daemon=True).start()
        for job in ("select_single", "select_single", "up"):
            s._jobs.put(job)
        self.wait(lambda: "volume_up" in did)
        self.assertEqual(did, ["play_pause", "volume_up"])  # the second press waits for nothing
        now, view = time.monotonic(), {"line1": "Radio", "line2": "Song"}
        self.assertEqual(s._shown_view(view, now), view)
        self.assertEqual(s._shown_view(view, now + 5)["line1"], "One moment...")
        go.set()
        self.wait(lambda: s._screen._notice and s._screen._notice[0] == ["Not now", "Bluetooth not connected"])
        self.wait(lambda: not s._running)
        self.assertEqual(s._shown_view(view, now + 5), view)
        s.stop()

    def test_level_light(self) -> None:
        level = [0.0]
        s = self.service(levels=lambda: level)
        seen = []
        for level[0] in (0.0, 0.3, 0.7, 0.95):
            seen.append(s._led("level", {"state": "playing"}))
        self.assertEqual(seen, [(0, 0, 0), (0, 1, 0), (1, 1, 0), (1, 0, 0)])
        self.assertEqual(s._led("level", {"state": "paused"}), (0, 0, 0))


class Rules(unittest.TestCase):
    def boards(self, fitted=None, on=False, radio_on=False, hat=""):
        radio = mock.Mock(fitted=False, fitted_board=None, board="si4705", retired=None, chip_info={})
        radio.busy.return_value = False
        radio.pins_held.return_value = None
        lcd = mock.Mock(fitted=fitted)
        lcd.enabled.return_value = on
        with mock.patch.object(gb, "_hat_product", return_value=hat):
            g = gb.GpioBoards(radio, lambda: radio_on, lambda: False, lambda: False, None, None, lcd)
            g.scan()
        return g

    def test_alone(self) -> None:
        for other in gb.SPECS:
            if other != "lcdplate":
                self.assertTrue(gb.conflict("lcdplate", other), other)

    def test_asked_only_on_a_clear_header(self) -> None:
        for kw, clear in (({}, True), ({"radio_on": True}, False), ({"hat": "Codec Zero"}, False)):
            self.boards(**kw).lcd.detect.assert_called_once_with(header_clear=clear)

    def test_offered_when_found(self) -> None:
        self.assertEqual(self.boards(fitted=True).refusal("lcdplate"), "")
        self.assertTrue(self.boards(fitted=False).refusal("lcdplate"))
        self.assertTrue(self.boards(fitted=True).refusal("blinkt"))


class Media(unittest.TestCase):
    STATIONS = [{"id": c, "name": c.upper(), "url": f"http://{c}", "favorite": c in "ac"} for c in "abcd"]

    def media(self, saved=None, props=None, favorites=False, queue=(), links=(), gone=False):
        props = {"idle-active": False, **(props or {})}
        self.calls = []
        mpv = SimpleNamespace(available=lambda: True, get_property_safe=lambda k, d=None: props.get(k, d),
                              track_info=lambda playing=False: {"title": props.get("title")}, _metadata_dict=lambda: {})
        player = SimpleNamespace(
            mpv=mpv, muted=False, saved_state=lambda: saved or {}, heard_volume=lambda: 40, _real_path=lambda p: p,
            _queue=lambda: list(queue),
            list_streams=lambda favorites_only=False: [s for s in self.STATIONS if s["favorite"] or not favorites_only],
        )
        play = {k: (lambda *a, k=k: self.calls.append((k, *a)) or (None if k == "resume" and gone else {}))
                for k in ("stream", "file", "recording", "link", "entry", "resume")}
        return lcd_media.LcdMedia(player, lambda: list(links), play, lambda: False, lambda: ("12:00", "box.local"),
                                  lambda: favorites)

    def go(self, m, n):
        found = m.target(n)
        if not found:
            return None
        found[1]()
        return found[0], self.calls[-1]

    def test_stations(self) -> None:
        on_b = {"source": "stream", "url": "http://b", "meta": {"id": "b"}}
        self.assertEqual(self.go(self.media(on_b), 1), ("C", ("stream", "c")))
        self.assertEqual(self.go(self.media(on_b), -2), ("D", ("stream", "d")))
        self.assertEqual(self.go(self.media({}), 1), ("A", ("stream", "a")))
        self.assertEqual(self.go(self.media({}), -1), ("D", ("stream", "d")))
        on_c = {"source": "stream", "url": "http://c", "meta": {"id": "c"}}
        self.assertEqual(self.go(self.media(on_c, favorites=True), 1), ("A", ("stream", "a")))

    def test_queue(self) -> None:
        queue = [{"filename": f"/m/{n}.mp3"} for n in ("one", "two", "three")]
        at = lambda pos, **p: self.media({"source": "usb_folder"}, {"playlist-pos": pos, **p}, queue=queue)  # noqa: E731
        self.assertEqual(self.go(at(0), 2), ("three", ("entry", 2)))
        self.assertIsNone(self.go(at(2), 1))
        self.assertEqual(self.go(at(2, **{"loop-playlist": "inf"}), 1), ("one", ("entry", 0)))
        self.assertEqual(self.go(at(1, **{"idle-active": True}), 1), ("Last played", ("resume",)))

    def test_what_was_on_is_gone(self) -> None:
        for source in ("recording", "usb", "file_playlist"):
            m = self.media({"source": source}, {"idle-active": True}, gone=True)
            self.assertEqual(self.go(m, 1), ("Last played", ("stream", "a")))

    def test_play_on_a_finished_file_starts_it_over(self) -> None:
        """mpv keeps a finished file open, paused on its last moment."""
        from backend.services.player import PlayerService

        for ended, want in ((True, [("seek", 0, "absolute"), ("pause", False)]), (False, [("pause", False)])):
            did, props = [], {"pause": True, "eof-reached": ended}
            p = PlayerService.__new__(PlayerService)
            p.radio, p._ensure_mpv, p.status = None, lambda: None, dict
            p.mpv = SimpleNamespace(get_property_safe=lambda k, d=None: props.get(k, d),
                                    command=lambda *a: did.append(a), pause=lambda v: did.append(("pause", v)))
            p.toggle_pause()
            self.assertEqual(did, want)

    def test_files_beside_it(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            for name in ("b.mp3", "A.flac", "c.ogg", "cover.jpg", ".hidden.mp3"):
                open(os.path.join(d, name), "w").close()
            on = lambda name: self.media({"source": "usb", "path": os.path.join(d, name)})  # noqa: E731
            self.assertEqual(self.go(on("b.mp3"), 1), ("c", ("file", os.path.join(d, "c.ogg"))))
            self.assertEqual(self.go(on("b.mp3"), -1)[0], "A")
            self.assertIsNone(self.go(on("c.ogg"), 1))
            self.assertIsNone(self.go(on("gone.mp3"), 1))

    def test_links(self) -> None:
        links = [{"id": "1", "title": "Mix", "url": "https://x/1"}, {"id": "2", "title": "Set", "url": "https://x/2"}]
        saved = {"source": "link", "url": "https://x/2", "meta": {"link_id": "2"}}
        self.assertEqual(self.go(self.media(saved, links=links), 1), ("Mix", ("link", "1")))

    def test_view(self) -> None:
        self.assertEqual(self.media(props={"idle-active": True}).view()["line1"], "12:00")
        on_b = {"source": "stream", "url": "http://b", "meta": {"id": "b", "name": "B", "genre": "Jazz"}}
        v = self.media(on_b, {"title": "Song"}).view()
        self.assertEqual((v["state"], v["line1"], v["line2"], v["volume"]), ("playing", "B", "Song", 40))
        self.assertEqual(self.media(on_b, {"title": "b"}).view()["line2"], "Jazz")
        riviera = {"source": "stream", "meta": {"name": "RIVIERA RADIO Monte Carlo", "genre": "Pop"}}
        self.assertEqual(self.media(riviera, {"title": "RivieraRadio"}).view()["line2"], "Pop")
        bbc = "bbc_6music-audio=320000.norewind.m3u8"  # no song title: mpv gives the file name
        self.assertEqual(self.media(on_b, {"title": bbc, "filename": bbc}).view()["line2"], "Jazz")
        self.assertEqual(self.media(on_b, {"title": "x", "pause": True}).view()["line2"], "Paused")


if __name__ == "__main__":
    unittest.main()
