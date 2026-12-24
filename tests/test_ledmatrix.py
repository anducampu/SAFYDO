"""5x5 RGB matrix: header rules, pixel map, power cap, layouts, config.txt.

Run from the repo root: python3 -m unittest tests.test_ledmatrix
"""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest import mock

from backend.services import gpio_boards as gb
from backend.services import ledmatrix as lm


class Rules(unittest.TestCase):
    def test_matrix_and_fm_tx_share_gpio_4(self) -> None:
        # The breakout's INT sits on pin 7 = GPIO 4, the transmitter's pin.
        self.assertIn("GPIO 4", gb.conflict("ledmatrix", "fmtx"))
        self.assertIn("GPIO 4", gb.conflict("fmtx", "ledmatrix"))

    def test_led_meters_exclude_each_other(self) -> None:
        self.assertTrue(gb.conflict("ledmatrix", "blinkt"))
        self.assertTrue(gb.conflict("blinkt", "ledmatrix"))

    def test_alone_boards(self) -> None:
        for other in ("fmtx", "ledmatrix", "blinkt"):
            for board in ("dabboard", "si4705", "hat:Codec Zero"):
                self.assertTrue(gb.conflict(board, other), (board, other))

    def test_unknown_board_is_alone(self) -> None:
        self.assertIn("own", gb.conflict("something-new", "fmtx"))

    def test_shared_pins_and_addresses(self) -> None:
        a = gb.BoardSpec("a", "A", pins=gb.I2C_PINS, i2c=frozenset({0x74}), alone=False, rail_3v3_ma=100)
        b = gb.BoardSpec("b", "B", pins=gb.I2C_PINS, i2c=frozenset({0x40}), alone=False)
        c = gb.BoardSpec("c", "C", pins=gb.I2C_PINS, i2c=frozenset({0x74}), alone=False)
        d = gb.BoardSpec("d", "D", pins=frozenset({3, 4}), alone=False)
        big = gb.BoardSpec("e", "E", pins=frozenset({5}), alone=False, rail_3v3_ma=200)
        with mock.patch.dict(gb.SPECS, {"a": a, "b": b, "c": c, "d": d, "e": big}):
            self.assertEqual(gb.conflict("a", "b"), "")        # I2C, other address
            self.assertIn("0x74", gb.conflict("a", "c"))       # same address
            self.assertIn("GPIO 3", gb.conflict("a", "d"))     # a non-I2C pin user
            self.assertIn("3.3 V", gb.conflict("a", "e"))      # power budget

    def test_every_pair_is_listed(self) -> None:
        n = len(gb.SPECS)
        boards = gb.GpioBoards(mock.Mock(fitted=None, fitted_board=None), lambda: False, lambda: False)
        self.assertEqual(len(boards.rules()), n * (n - 1) // 2)


class FakeMatrix:
    def __init__(self, fitted=None, on=False) -> None:
        self.fitted, self._on, self.retired = fitted, on, None

    def enabled(self) -> bool:
        return self._on


def boards(radio_fitted=None, board=None, matrix=None, fmtx=False, blinkt=False, radio_on=False, hat=""):
    radio = mock.Mock(fitted=radio_fitted, fitted_board=board, board=board or "dabboard", retired=None)
    radio.pins_held.return_value = None
    radio.chip_info = {}
    g = gb.GpioBoards(radio, lambda: radio_on, lambda: blinkt, lambda: fmtx, matrix)
    g.hat = hat
    return g


class Refusal(unittest.TestCase):
    def test_matrix_offered_on_an_empty_header_when_it_answered(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True))
        self.assertEqual(g.refusal("ledmatrix"), "")
        self.assertTrue(g.matrix_offered())

    def test_matrix_not_offered_when_it_did_not_answer(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=False))
        self.assertIn("0x74", g.refusal("ledmatrix"))

    def test_matrix_not_offered_with_a_tuner(self) -> None:
        for board in ("dabboard", "si4705"):
            g = boards(radio_fitted=True, board=board, matrix=FakeMatrix(fitted=True))
            self.assertIn("tuner", g.refusal("ledmatrix"))

    def test_matrix_not_offered_with_a_hat(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True), hat="Codec Zero")
        self.assertIn("Codec Zero", g.refusal("ledmatrix"))

    def test_fm_tx_refused_with_the_matrix_on_the_header(self) -> None:
        for on in (False, True):  # fitted is enough: its INT is on GPIO 4
            g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True, on=on))
            self.assertIn("GPIO 4", g.refusal("fmtx"))
            self.assertFalse(g.fmtx_offered())

    def test_matrix_refused_while_fm_tx_runs(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True), fmtx=True)
        self.assertIn("FM transmitter", g.refusal("ledmatrix"))

    def test_blinkt_refused_with_the_matrix(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True))
        self.assertIn("5x5", g.refusal("blinkt"))
        self.assertFalse(g.blinkt_offered())

    def test_matrix_refused_while_blinkt_on(self) -> None:
        g = boards(radio_fitted=False, matrix=FakeMatrix(fitted=True), blinkt=True)
        self.assertIn("Blinkt", g.refusal("ledmatrix"))

    def test_fm_tx_still_takes_over_from_the_blinkt(self) -> None:
        g = boards(radio_fitted=False, blinkt=True)
        self.assertEqual(g.refusal("fmtx"), "")

    def test_old_rules_hold(self) -> None:
        # A tuner on the header: no FM TX, no Blinkt.
        g = boards(radio_fitted=True, board="dabboard", radio_on=True)
        self.assertTrue(g.refusal("fmtx"))
        self.assertTrue(g.refusal("blinkt"))
        self.assertEqual(g.refusal("dabboard"), "")


class Chip(unittest.TestCase):
    def test_pixel_map_is_one_to_one(self) -> None:
        idx = {lm._buf_index(x, y) for x in range(5) for y in range(5)}
        self.assertEqual(idx, set(range(25)))
        regs = [r for i in range(25) for r in lm._LOOKUP[i]]
        self.assertEqual(len(regs), len(set(regs)))
        self.assertTrue(all(0 <= r < 144 for r in regs))

    def test_gamma(self) -> None:
        self.assertEqual(len(lm.GAMMA), 256)
        self.assertEqual((lm.GAMMA[0], lm.GAMMA[255]), (0, 255))
        self.assertEqual(list(lm.GAMMA), sorted(lm.GAMMA))

    def test_full_white_is_capped(self) -> None:
        white = [[(255, 255, 255)] * 5 for _ in range(5)]
        pwm = lm.to_pwm(white, 1.0)
        self.assertLessEqual(lm.estimate_ma(pwm), lm.CURRENT_CAP_MA + 0.5)
        self.assertLessEqual(lm.CURRENT_CAP_MA, gb.SPECS["ledmatrix"].rail_3v3_ma)

    def test_small_frames_are_not_scaled(self) -> None:
        px = [[(0, 0, 0)] * 5 for _ in range(5)]
        px[4][0] = (0, 220, 60)
        pwm = lm.to_pwm(px, 0.5)
        self.assertEqual(sorted(v for v in pwm if v), sorted(v for v in (lm.GAMMA[110], lm.GAMMA[30]) if v))


class Layouts(unittest.TestCase):
    def lit(self, px) -> set[tuple[int, int]]:
        return {(x, y) for y in range(5) for x in range(5) if px[y][x] != (0, 0, 0)}

    def test_silence_is_dark(self) -> None:
        r = lm.Renderer()
        for layout in lm.LAYOUTS:
            self.assertEqual(self.lit(r.render(layout, [0.0, 0.0], now=100.0)), set(), layout)

    def test_bars(self) -> None:
        r = lm.Renderer()
        px = r.render("bars", [1.0, 0.4], now=1.0)
        lit = self.lit(px)
        self.assertTrue({(0, y) for y in range(5)} <= lit)       # left full
        self.assertIn((3, 4), lit)                                # right bottom
        self.assertNotIn((3, 0), lit)                             # right not full
        self.assertFalse(any(x == 2 for x, _ in lit))             # middle dark
        self.assertEqual(px[0][0], lm.RED)
        self.assertEqual(px[4][0], lm.GREEN)

    def test_bars_peak_holds(self) -> None:
        r = lm.Renderer()
        r.render("bars", [1.0, 1.0], now=1.0)
        px = r.render("bars", [0.2, 0.2], now=1.3)
        self.assertNotEqual(px[0][0], (0, 0, 0))  # peak dot at the top

    def test_history_scrolls(self) -> None:
        r = lm.Renderer()
        r.render("history", [1.0, 1.0], now=1.0)
        px = r.render("history", [0.0, 0.0], now=1.2)
        lit = self.lit(px)
        self.assertIn((4, 4), lit)          # the loud slice entered on the right
        px = r.render("history", [0.0, 0.0], now=1.4)
        self.assertIn((3, 4), self.lit(px))  # and moved one column left

    def test_pulse_rings(self) -> None:
        r = lm.Renderer()
        quiet = self.lit(r.render("pulse", [0.3, 0.3], now=1.0))
        self.assertEqual(quiet, {(2, 2)})
        loud = self.lit(r.render("pulse", [1.0, 1.0], now=1.1))
        self.assertEqual(len(loud), 25)
        left_only = self.lit(r.render("pulse", [1.0, 0.0], now=1.2))
        self.assertTrue(all(x <= 2 for x, _ in left_only))


class Rotation(unittest.TestCase):
    def frame(self):
        px = lm._blank()
        px[0][0] = (1, 0, 0)  # top-left marker
        return px

    def at(self, px):
        return [(x, y) for y in range(5) for x in range(5) if px[y][x] != (0, 0, 0)]

    def test_quarter_turns_clockwise(self) -> None:
        self.assertEqual(self.at(lm.rotate(self.frame(), 0)), [(0, 0)])
        self.assertEqual(self.at(lm.rotate(self.frame(), 90)), [(4, 0)])
        self.assertEqual(self.at(lm.rotate(self.frame(), 180)), [(4, 4)])
        self.assertEqual(self.at(lm.rotate(self.frame(), 270)), [(0, 4)])

    def test_validated(self) -> None:
        cfg: dict = {}
        svc = lm.LedMatrixService(cfg.get, cfg.__setitem__)
        with self.assertRaises(ValueError):
            svc.update({"rotation": 45})
        svc.update({"rotation": "270", "layout": "bands"})
        self.assertEqual((svc.settings()["rotation"], svc.settings()["layout"]), (270, "bands"))


class Bands(unittest.TestCase):
    def test_layout_bass_left(self) -> None:
        r = lm.Renderer()
        px = r.render("bands", [0.5, 0.5], now=1.0, bands=[1.0, 0.6, 0.0, 0.0, 0.2])
        col = lambda x: sum(px[y][x] != (0, 0, 0) for y in range(5))
        self.assertEqual([col(x) for x in range(5)], [5, 3, 0, 0, 1])

    def test_band_peaks_hold(self) -> None:
        r = lm.Renderer()
        r.render("bands", [0, 0], now=1.0, bands=[0, 0, 1.0, 0, 0])
        px = r.render("bands", [0, 0], now=1.3, bands=[0, 0, 0.0, 0, 0])
        self.assertNotEqual(px[0][2], (0, 0, 0))

    def test_branch_only_when_wanted(self) -> None:
        from backend.services.spectrum import SpectrumTap

        t = SpectrumTap()
        self.assertNotIn("vizbands", t.filter_specs()[0])
        self.assertEqual(t.bands(), [0.0] * 5)
        t.bands_wanted = True
        self.assertNotEqual(t.bands_wanted, t.bands_built)  # main.py rebuilds now
        g = t.filter_specs()[0]
        self.assertTrue(t.bands_built)
        self.assertIn("aresample=24000,asplit=2[vizvu][vizbands];[vizvu]", g)
        self.assertEqual(g.count("aresample"), 1)
        self.assertEqual(g.count("bandpass="), 5)
        self.assertTrue(g.endswith("[vizmain]anull]"))


def read(path: str) -> str:
    with open(path) as fh:
        return fh.read()


class BootBlock(unittest.TestCase):
    def test_add_remove(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.txt")
            with open(path, "w") as fh:
                fh.write("[all]\ndtparam=audio=off")  # no final newline
            lm.set_boot_block(True, path)
            lm.set_boot_block(True, path)  # idempotent
            text = read(path)
            self.assertEqual(text.count(lm.BEGIN), 1)
            self.assertIn("dtparam=audio=off\n# BEGIN", text)
            self.assertTrue(lm.boot_block_present(path))
            lm.set_boot_block(False, path)
            self.assertEqual(read(path), "[all]\ndtparam=audio=off\n")

    def test_other_i2c_users(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "config.txt")
            with open(path, "w") as fh:
                fh.write("#dtparam=i2c_arm=on\n" + lm.BLOCK)
            self.assertFalse(lm._other_i2c_users(path))
            with open(path, "a") as fh:
                fh.write("dtparam=i2c_arm=on\n")
            self.assertTrue(lm._other_i2c_users(path))


if __name__ == "__main__":
    unittest.main()
