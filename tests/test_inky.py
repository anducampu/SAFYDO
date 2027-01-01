"""Inky pHAT: safe detection, header rules, picture planes, refresh pacing.

Run from the repo root: python3 -m unittest tests.test_inky
"""

from __future__ import annotations

import os
import struct
import sys
import tempfile
import types
import unittest
from unittest import mock

from backend.services import gpio_boards as gb
from backend.services import inky, inky_panel as ip

W, H = ip.SIZES[2]


class FakeLg(types.ModuleType):
    """A header. `board(level_of_rst, soft_reset)` -> the level a board drives on
    BUSY, or None for undriven. Records every line driven."""

    SET_PULL_UP, SET_PULL_DOWN = 32, 64

    def __init__(self, board=lambda rst: None) -> None:
        super().__init__("lgpio")
        self.board, self.pull, self.out, self.driven = board, {}, {}, set()

    def gpiochip_open(self, n):
        return 1

    def gpiochip_close(self, h):
        pass

    def gpio_free(self, h, pin):
        self.out.pop(pin, None)

    def gpio_claim_input(self, h, pin, pull=0):
        self.out.pop(pin, None)
        self.pull[pin] = pull

    def gpio_claim_output(self, h, pin, level=0):
        self.driven.add(pin)
        self.out[pin] = level

    def gpio_write(self, h, pin, level):
        self.driven.add(pin)
        self.out[pin] = level

    def gpio_read(self, h, pin):
        pulled = 1 if self.pull.get(pin) == self.SET_PULL_UP else 0
        if pin == ip.BUSY:
            rst = self.out.get(ip.RST, 1 if self.pull.get(ip.RST) == self.SET_PULL_UP else 0)
            level = self.board(rst)
            return pulled if level is None else level
        return self.out.get(pin, pulled)


def probe(board, eeprom=None, **kw):
    lg = FakeLg(board)
    with mock.patch.dict(sys.modules, {"lgpio": lg}), \
         mock.patch("backend.services.leds._gpiochip_candidates", return_value=[0]), \
         mock.patch.object(ip, "_read_eeprom", return_value=eeprom), \
         mock.patch("backend.services.si4705.set_reset"), \
         mock.patch.object(ip, "RESET_S", 0.001), mock.patch.object(ip.time, "sleep"):
        return ip.probe(**kw), lg


class Probe(unittest.TestCase):
    def test_empty_header_is_only_listened_to(self) -> None:
        found, lg = probe(lambda rst: None)
        self.assertIs(found, False)
        self.assertEqual(lg.driven, set())

    def test_v1_and_v2(self) -> None:
        found, lg = probe(lambda rst: 1 if rst else None)
        self.assertEqual((found["found"], found["version"]), (True, 1))
        self.assertNotIn(ip.MOSI, lg.driven)  # 0x12 would refresh a v1
        found, lg = probe(lambda rst: 0 if rst else None)
        self.assertEqual((found["found"], found["version"]), (True, 2))
        self.assertNotIn(ip.BUSY, lg.driven)

    def test_busy_is_never_driven(self) -> None:
        for board in (lambda r: 1, lambda r: 0, lambda r: 1 if r else None):
            _, lg = probe(board)
            self.assertNotIn(ip.BUSY, lg.driven)

    def test_a_board_that_never_moves_the_line_is_only_maybe(self) -> None:
        found, _ = probe(lambda rst: 1)  # a button's pull-up, say
        self.assertEqual((found["found"], found["maybe"]), (False, True))

    def test_deep_sleep_is_woken_only_when_in_use(self) -> None:
        state = {"awake": False}

        def asleep(rst):
            if not rst:
                state["awake"] = True
            return (0 if rst else None) if state["awake"] else None

        self.assertIs(probe(asleep)[0], False)
        self.assertTrue(probe(asleep, may_reset=True)[0]["found"])
        self.assertIs(probe(lambda rst: None, may_reset=True)[0], False)  # really gone

    def test_low_does_not_count_with_the_si4705_set_up(self) -> None:
        found, lg = probe(lambda rst: 0, tuner_configured=True)
        self.assertIs(found, False)
        self.assertEqual(lg.driven, {ip.BUSY})  # its RST goes back low, as config.txt had it

    def test_eeprom(self) -> None:
        raw = struct.pack("<HHBBB22p", 212, 104, 2, 12, 1, b"2019-01-01 00:00:00.0")
        self.assertEqual(ip.parse_eeprom(raw)["variant"], 1)
        self.assertIsNone(ip.parse_eeprom(b"\xff" * 29))
        self.assertIsNone(ip.parse_eeprom(bytes(29)))
        big = ip.judge(0, True, {"width": 250, "height": 122, "variant": 10})
        self.assertTrue(big["unsupported"])
        self.assertFalse(big["found"])
        red = ip.judge(0, True, {"width": 250, "height": 122, "variant": 11})
        self.assertEqual((red["found"], red["version"]), (True, 3))
        four = ip.judge(1, True, {"width": 250, "height": 122, "variant": 23})
        self.assertEqual((four["found"], four["version"], four["unsupported"]), (True, 4, False))


class FakeInky:
    def __init__(self, fitted=None, maybe=False, on=False, unsupported=False) -> None:
        self.fitted, self.maybe, self._on = fitted, maybe, on
        self.info = {"unsupported": unsupported}

    def enabled(self):
        return self._on

    def holds_header(self):
        return bool(self.fitted or self.maybe)

    def detect(self, tuner_configured=False):
        return self.fitted

    def retire_missing(self):
        return None


def boards(ink, busy=False):
    radio = mock.Mock(fitted=False, fitted_board=None, board="dabboard", retired=None, chip_info={})
    radio.busy.return_value = busy
    radio.pins_held.return_value = None
    return gb.GpioBoards(radio, lambda: False, lambda: False, lambda: False, None, ink)


class Rules(unittest.TestCase):
    def test_runs_alone(self) -> None:
        for other in gb.SPECS:
            if other != "inkyphat":
                self.assertTrue(gb.conflict("inkyphat", other), other)

    def test_found_blocks_everything_and_no_tuner_probe_runs(self) -> None:
        for ink in (FakeInky(fitted=True), FakeInky(maybe=True)):
            g = boards(ink)
            g.scan()
            g.radio.detect.assert_not_called()
            g.radio.header_taken.assert_called_once_with(certain=bool(ink.fitted))
            self.assertEqual(g.refusal("inkyphat"), "")
            for other in ("fmtx", "blinkt"):
                self.assertTrue(g.refusal(other), other)

    def test_not_there(self) -> None:
        g = boards(FakeInky(fitted=False))
        g.scan()
        g.radio.detect.assert_called_once_with(others=False)
        self.assertTrue(g.refusal("inkyphat"))
        self.assertEqual(g.refusal("fmtx"), "")

    def test_could_not_listen_means_gpio_17_is_not_driven(self) -> None:
        g = boards(FakeInky(fitted=None))
        g.scan()
        g.radio.detect.assert_called_once_with(others=True)

    def test_stands_down_while_a_tuner_runs(self) -> None:
        ink = FakeInky(fitted=True)
        ink.detect = mock.Mock(side_effect=AssertionError("probed"))
        boards(ink, busy=True).scan()

    def test_other_size_refused(self) -> None:
        self.assertIn("another model", boards(FakeInky(maybe=True, unsupported=True)).refusal("inkyphat"))


class Picture(unittest.TestCase):
    def blank(self):
        return [bytearray(W) for _ in range(H)]

    def test_planes(self) -> None:
        px = self.blank()
        for version, white in ((1, 0x00), (2, 0xFF)):
            black, red = ip.pack(px, version)
            self.assertEqual((len(black), len(red)), (2756, 2756))
            self.assertEqual((set(black), set(red)), ({white}, {0}))

    def test_corners_and_rotation(self) -> None:
        px = self.blank()
        px[H - 1][0] = ip.BLACK  # bottom left is the panel's first bit
        px[0][W - 1] = ip.RED     # top right is its last
        black, red = ip.pack(px, 1)
        self.assertEqual((black[0], red[-1]), (0x80, 0x01))
        black, red = ip.pack(px, 1, 180)
        self.assertEqual((black[-1], red[0]), (0x01, 0x80))
        self.assertEqual(ip.pack(px, 2)[0][0], 0x7F)

    def test_250x122(self) -> None:
        w, h = ip.SIZES[3]
        px = [bytearray(w) for _ in range(h)]
        px[h - 1][0] = ip.BLACK  # bottom left: 8 spare columns come first
        px[0][w - 1] = ip.RED    # top right: 6 spare columns come after
        black, red = ip.pack(px, 3)
        self.assertEqual((len(black), len(red)), (250 * 17, 250 * 17))
        self.assertEqual((black[0], black[1], red[-1]), (0xFF, 0x7F, 1 << 6))

    def test_four_colours(self) -> None:
        w, h = ip.SIZES[4]
        px = [bytearray(w) for _ in range(h)]
        self.assertEqual(ip.pack_four(px), b"\x55" * (250 * 32))  # all white
        px[h - 1][0] = ip.BLACK    # bottom left is the first pixel sent
        px[h - 1][1] = ip.YELLOW   # one line further
        px[0][w - 1] = ip.RED      # top right: 6 spare columns come after
        out = ip.pack_four(px)
        self.assertEqual((out[0], out[32], out[-2]), (0x15, 0x95, 0x75))

    def test_four_colours_match_the_vendor(self) -> None:
        """Bit for bit what pimoroni/inky's inky_jd79661 sends for the picture."""
        try:
            import numpy as np
        except ImportError:
            self.skipTest("no numpy")
        w, h = ip.SIZES[4]
        ours = np.random.default_rng(1).integers(0, 4, (h, w), dtype="uint8")
        theirs = np.array([ip.JD_CODES[c] for c in range(4)], dtype="uint8")[ours]
        spare = np.full((6, w), ip.JD_CODES[ip.WHITE], dtype="uint8")
        flat = np.rot90(np.vstack((spare, theirs)), -1).flatten()
        want = (flat[::4] << 6 | flat[1::4] << 4 | flat[2::4] << 2 | flat[3::4]).astype("uint8").tobytes()
        self.assertEqual(ip.pack_four([bytes(row) for row in ours]), want)

    def test_yellow_logo_colours(self) -> None:
        for rgb in ((255, 220, 0), (255, 255, 0), (250, 190, 20)):
            self.assertTrue(ip._yellowish(*rgb) and not ip._reddish(*rgb), rgb)
        for rgb in ((255, 0, 0), (0, 200, 0), (255, 255, 255), (60, 55, 0), (255, 240, 200), (0, 0, 255)):
            self.assertFalse(ip._yellowish(*rgb), rgb)

    def test_luts(self) -> None:
        self.assertEqual({len(v) for v in ip.LUTS.values()}, {70})

    def test_render(self) -> None:
        try:
            import PIL  # noqa: F401
        except ImportError:
            self.skipTest("no Pillow")
        for version, (w, h) in ip.SIZES.items():
            for layout in ("day", "night"):
                for text in ("", "Ștefan Hrușcă - Colindă", "W" * 300, "a b " * 90):
                    for idle in (False, True):
                        pic = {"layout": layout, "head": text, "sub": text, "kind": text, "tile": text[:9],
                               "chips": [text, "MP3", None, ""], "foot": "x.local", "logo": "../nope.png", "idle": idle}
                        rows = ip.rows(ip.render(pic, version))
                        self.assertEqual((len(rows), len(rows[0])), (h, w))
                        self.assertLessEqual(set(b"".join(rows)), {0, 1, 2, 3} if version == 4 else {0, 1, 2})

    def test_logo(self) -> None:
        try:
            from PIL import Image
        except ImportError:
            self.skipTest("no Pillow")
        with tempfile.TemporaryDirectory() as d, mock.patch.object(ip, "LOGO_DIR", ip.Path(d)):
            wide = Image.new("RGB", (300, 100), (220, 0, 0))
            wide.paste((255, 255, 255), (100, 20, 200, 80))
            wide.save(os.path.join(d, "a.png"))
            with open(os.path.join(d, "b.png"), "wb") as fh:
                fh.write(b"not a picture")
            self.assertEqual(ip._logo("a.png", 64).size, (64, 64))
            # A red logo with white in it: no black, whatever the shade of red
            # (Riviera Radio came out black, 2026-12-22).
            for shade in ((211, 15, 46), (230, 0, 0), (255, 60, 50), (238, 40, 140)):
                im = Image.new("RGB", (180, 180), shade)
                im.paste((255, 255, 255), (60, 60, 120, 120))
                im = im.resize((90, 90), Image.LANCZOS)
                im.save(os.path.join(d, "red.png"))
                px = list(ip._logo("red.png", 64).getdata())
                self.assertEqual(set(px), {ip.RED, ip.WHITE}, shade)
                self.assertNotIn(ip.RED, ip._logo("red.png", 64, "mono").getdata())
            blue = Image.new("RGB", (90, 90), (20, 60, 200))
            blue.paste((255, 255, 255), (30, 30, 60, 60))
            blue.save(os.path.join(d, "blue.png"))
            self.assertEqual(set(ip._logo("blue.png", 64).getdata()), {ip.BLACK, ip.WHITE})
            Image.new("RGBA", (50, 50), (0, 0, 0, 0)).save(os.path.join(d, "empty.png"))
            self.assertIsNone(ip._logo("empty.png", 64))
            with mock.patch.object(ip, "VERSIONS_DIR", ip.Path(d) / "epaper"):
                ip.make_versions("red.png")
                self.assertEqual(len(list((ip.Path(d) / "epaper").iterdir())), len(ip.LOGO_STYLES))
            # An .ico whose directory says 16x16 around a 3000x3000 PNG.
            import io

            png = io.BytesIO()
            Image.new("1", (3000, 3000)).save(png, "PNG")
            data = png.getvalue()
            with open(os.path.join(d, "bomb.ico"), "wb") as fh:
                fh.write(struct.pack("<HHH", 0, 1, 1) + struct.pack("<BBBBHHII", 16, 16, 0, 0, 1, 32, len(data), 22) + data)
            Image.new("1", (3000, 3000)).save(os.path.join(d, "bomb.png"))
            with mock.patch.object(Image.Image, "convert") as decoded:
                self.assertIsNone(ip._logo("bomb.ico", 64))
                self.assertIsNone(ip._logo("bomb.png", 64))
                decoded.assert_not_called()
            for bad in ("b.png", "c.png", "", "x.svg"):
                self.assertIsNone(ip._logo(bad, 64))


class Sequence(unittest.TestCase):
    def run_panel(self, version, busy):
        sent = []
        spi = mock.Mock()
        spi.send.side_effect = lambda d: sent.append((lg.out.get(ip.DC), bytes(d)))
        lg = FakeLg()
        lg.board = lambda rst: busy(sent)
        with mock.patch.object(ip.time, "sleep"):
            ip.Panel(lg, 1, spi, version).show(b"\x01" * 2756, b"\x02" * 2756)
        return [d[0] for dc, d in sent if dc == 0], sent

    def test_v2(self) -> None:
        # Busy (high) for a while after 0x20.
        polls = iter([1] * 5 + [0] * 1000)
        cmds, sent = self.run_panel(2, lambda s: next(polls) if (0, b"\x20") in s else 0)
        self.assertEqual(cmds[0], 0x12)
        self.assertEqual(cmds[-3:], [0x22, 0x20, 0x10])
        self.assertIn((1, b"\x02" * 2756), sent)

    def test_v3(self) -> None:
        polls = iter([1] * 5 + [0] * 1000)
        cmds, sent = self.run_panel(3, lambda s: next(polls) if (0, b"\x20") in s else 0)
        self.assertEqual(cmds, [0x12, 1, 0x3A, 0x3B, 0x11, 0x44, 0x45, 0x2C, 0x32, 0x3C, 0x4E, 0x4F, 0x24, 0x26, 0x20])
        self.assertIn((1, bytes(ip.LUT_SSD1608)), sent)

    def test_v1(self) -> None:
        polls = iter([0] * 5 + [1] * 1000)
        cmds, _ = self.run_panel(1, lambda s: next(polls) if (0, b"\x12") in s else 1)
        self.assertEqual(cmds[:3], [0x01, 0x06, 0x04])
        self.assertEqual(cmds[-1], 0x02)

    def test_no_refresh_is_an_error(self) -> None:
        clock = iter(range(10000))
        with mock.patch.object(ip.time, "monotonic", lambda: next(clock)):
            with self.assertRaises(ip.PanelError):
                self.run_panel(2, lambda s: 0)


class Pace(unittest.TestCase):
    def test_due(self) -> None:
        def due(now, shown, want, since, last):
            return inky.due(now, shown, want, since, last, 180, 8)

        a, b = {"key": "a"}, {"key": "b"}
        self.assertFalse(due(2, None, a, 0, None))     # still settling
        self.assertTrue(due(9, None, a, 0, None))
        self.assertFalse(due(50, a, b, 5, 0))          # another station, too soon
        self.assertTrue(due(61, a, b, 5, 0))
        self.assertFalse(due(9999, a, a, 0, 0))        # nothing new
        self.assertTrue(due(86401, a, a, 0, 0))
        t1, t2 = {"key": "f:1", "group": "f"}, {"key": "f:2", "group": "f"}
        self.assertFalse(due(100, t1, t2, 5, 0))       # the next file waits longer
        self.assertTrue(due(181, t1, t2, 5, 0))
        self.assertTrue(due(61, t1, b, 5, 0))          # leaving the folder doesn't

    def test_same_media_is_never_drawn_twice(self) -> None:
        look = {"layout": "day", "rotation": 0}
        alone = {"key": "file:/m/a.mp3", "group": "", **look}
        folder = {"key": "file:/m/a.mp3", "group": "usb_folder:x", **look}
        self.assertFalse(inky.due(9999, alone, folder, 0, 0, 180, 8))
        self.assertTrue(inky.due(9999, alone, {**folder, "layout": "night"}, 0, 0, 180, 8))
        self.assertTrue(inky.due(9999, alone, {**folder, "key": "file:/m/b.mp3"}, 0, 0, 180, 8))

    def test_source_keys(self) -> None:
        try:
            from backend import main
        except ImportError:
            self.skipTest("needs FastAPI")
        player, radio = mock.Mock(), mock.Mock(listening=False)
        player._real_path = lambda p: p
        player.get_stream.return_value = None

        def key(source, path="", **saved):
            player.mpv.get_property_safe.side_effect = lambda name, default=None: {"path": path}.get(name, False)
            player.saved_state.return_value = {"source": source, "meta": {}, **saved}
            return main._inky_source()["key"]

        with mock.patch.object(main, "get_player", lambda: player), mock.patch.object(main, "get_radio", lambda: radio):
            f = "/media/usb/a.mp3"
            self.assertEqual({key("usb_folder", f), key("file_playlist", f)}, {f"file:{f}"})
            for single in ("usb", "recording"):
                player.saved_state.return_value = {"source": single, "path": f, "meta": {}}
                self.assertEqual(main._inky_source()["key"], f"file:{f}")
            u = "https://example.org/v"
            self.assertEqual({key("link", url=u), key("link_playlist", f"ytdl://{u}")}, {f"link:{u}"})

    def test_worker_draws_only_on_a_new_source(self) -> None:
        clock = [1000.0]
        src = {"key": "s:1", "settle": 8}
        plan = {20: "s:2", 24: "s:3", 100: "idle", 110: "s:3"}  # zap, then a short stop
        drawn = []
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(inky, "SHOWN_FILE", inky.Path(d) / "shown.json"), \
             mock.patch.object(inky.time, "monotonic", lambda: clock[0]):
            svc = inky.InkyService({"inky.enabled": "true"}.get, lambda k, v: None, lambda: dict(src), lambda: {"head": src["key"]})
            svc.info = {"version": 3}
            svc._refresh = lambda job: drawn.append((clock[0] - 1000, job["picture"]["head"])) or True

            def step(_timeout):
                clock[0] += 2
                src["key"] = plan.get(clock[0] - 1000, src["key"])
                src["settle"] = 60 if src["key"] == "idle" else 8
                svc._stop = clock[0] > 1400

            svc._wake = mock.Mock(wait=step)
            svc._run()
            self.assertEqual([k for _, k in drawn], ["s:1", "s:3"])
            self.assertEqual(svc._load_shown()["key"], "s:3")  # and after a restart

    def test_never_faster_than_three_minutes(self) -> None:
        self.assertGreaterEqual(min(inky.REFRESH_CHOICES), 3)
        cfg: dict = {}
        svc = inky.InkyService(cfg.get, cfg.__setitem__, dict, dict)
        with self.assertRaises(ValueError):
            svc.update({"refresh_min": 1, "layout": "night"})
        self.assertEqual(cfg, {})
        cfg["inky.refresh_min"] = "0"
        self.assertEqual(svc.settings()["refresh_min"], 3)


class BootBlock(unittest.TestCase):
    def test_add_remove(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.txt")
            with open(path, "w") as fh:
                fh.write("[all]\ndtparam=audio=off")
            inky.set_boot_block(True, path)
            inky.set_boot_block(True, path)
            with open(path) as fh:
                self.assertEqual(fh.read().count(inky.BEGIN), 1)
            self.assertFalse(inky._other_spi_users(path))
            inky.set_boot_block(False, path)
            with open(path) as fh:
                self.assertEqual(fh.read(), "[all]\ndtparam=audio=off\n")


class FourColourPanel(unittest.TestCase):
    """The JD79661 against a simulated one: order of the commands, BUSY."""

    def panel(self, dead=False):
        lg, sent, state = FakeLg(), [], {"until": 0}

        class Spi:
            def send(self, data):
                if lg.out.get(ip.DC):
                    sent[-1][1].extend(data)
                else:
                    sent.append((data[0], bytearray()))
                    if data[0] in (0x04, 0x12, 0x02):
                        state["until"] = 3  # busy for the next reads

        def board(_rst):
            if dead:
                return None
            state["until"] -= 1
            return 0 if state["until"] >= 0 else 1

        lg.board = board
        return ip.Panel(lg, 1, Spi(), 4), sent

    def test_a_refresh(self) -> None:
        panel, sent = self.panel()
        with mock.patch.object(ip, "RESET_S", 0.001), mock.patch.object(ip.time, "sleep"):
            panel.show(b"\x55" * 8000)
        order = [c for c, _ in sent]
        self.assertEqual([c for c in order if c in (0x10, 0x04, 0x12, 0x02, 0x07)], [0x10, 0x04, 0x12, 0x02, 0x07])
        self.assertEqual(len(dict(sent)[0x10]), 8000)
        self.assertEqual(bytes(dict(sent)[0x61]), b"\x00\x80\x00\xfa")

    def test_a_panel_that_is_gone_is_an_error(self) -> None:
        panel, _ = self.panel(dead=True)
        clock = iter(range(10000))
        with mock.patch.object(ip.time, "sleep"), mock.patch.object(ip.time, "monotonic", lambda: next(clock)):
            with self.assertRaises(ip.PanelError):
                panel.show(b"")


if __name__ == "__main__":
    unittest.main()
