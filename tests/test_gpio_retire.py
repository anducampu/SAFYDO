"""A configured FM tuner that no longer answers is switched off at start.

Run from the repo root: python3 -m unittest tests.test_gpio_retire
"""

from __future__ import annotations

import unittest
from unittest import mock

from backend.services import radio as radio_mod
from backend.services import radio_detect, si4705
from backend.services.gpio_boards import GpioBoards
from backend.services.radio import RadioService


def make_radio(cfg: dict) -> RadioService:
    r = RadioService.__new__(RadioService)
    RadioService.__init__(
        r,
        player=mock.Mock(),
        install_dir=mock.Mock(),
        state_dir=mock.MagicMock(),
        cfg_get=lambda k: cfg.get(k),
        cfg_set=lambda k, v: cfg.__setitem__(k, v),
    )
    r._capture_active = lambda: False  # type: ignore[method-assign]
    return r


class Retire(unittest.TestCase):
    def setUp(self) -> None:
        self.cfg = {"radio.enabled": "true", "radio.board": "si4705"}
        self.overlay = ["si4705"]
        patches = [
            mock.patch.object(RadioService, "board_supported", staticmethod(lambda: True)),
            mock.patch.object(radio_mod, "radio_overlay_board", lambda: self.overlay[0]),
            mock.patch.object(radio_mod, "radio_overlay_configured", lambda: bool(self.overlay[0])),
            mock.patch.object(RadioService, "_process_running", staticmethod(lambda name: False)),
        ]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        self.radio = make_radio(self.cfg)
        self.disabled: list[bool] = []

        def set_enabled(on: bool) -> None:
            self.disabled.append(on)
            self.cfg["radio.enabled"] = "true" if on else "false"
            self.overlay[0] = None if not on else self.overlay[0]

        self.radio.set_enabled = set_enabled  # type: ignore[method-assign]
        self.boards = GpioBoards(
            self.radio,
            lambda: self.radio.enabled() or bool(self.overlay[0]),
            lambda: False,
        )

    def test_missing_si4705_is_switched_off(self) -> None:
        with mock.patch.object(si4705, "probe_configured", return_value=False), \
             mock.patch.object(radio_detect, "probe", return_value=False), \
             mock.patch.object(si4705, "probe", return_value=False):
            summary = self.boards.scan()
        self.assertEqual(self.disabled, [False])
        self.assertEqual(summary["retired"]["board"], "si4705")
        self.assertIsNone(summary["active"])
        self.assertFalse(self.boards.refusal("fmtx"))
        self.assertFalse(self.boards.refusal("blinkt"))

    def test_present_si4705_is_kept(self) -> None:
        rev = {"part_number": 5, "part": "Si4705"}
        with mock.patch.object(si4705, "probe_configured", return_value=rev):
            summary = self.boards.scan()
        self.assertEqual(self.disabled, [])
        self.assertEqual(summary["active"], "si4705")
        self.assertTrue(self.radio.fitted)

    def test_could_not_ask_changes_nothing(self) -> None:
        with mock.patch.object(si4705, "probe_configured", return_value=None):
            self.boards.scan()
        self.assertEqual(self.disabled, [])
        self.assertIsNone(self.radio.retired)

    def test_never_probed_while_listening(self) -> None:
        self.radio.listening = True
        with mock.patch.object(si4705, "probe_configured", side_effect=AssertionError("probed")):
            self.boards.scan()
        self.assertEqual(self.disabled, [])

    def test_missing_dabboard_is_switched_off(self) -> None:
        self.cfg["radio.board"] = "dabboard"
        self.overlay[0] = "dabboard"
        with mock.patch.object(radio_detect, "probe_configured", return_value=False), \
             mock.patch.object(radio_detect, "probe", return_value=False), \
             mock.patch.object(si4705, "probe", return_value=False):
            summary = self.boards.scan()
        self.assertEqual(self.disabled, [False])
        self.assertEqual(summary["retired"]["board"], "dabboard")

    def test_dabboard_not_probed_under_radio_cli(self) -> None:
        self.overlay[0] = "dabboard"
        with mock.patch.object(RadioService, "_process_running", staticmethod(lambda name: True)), \
             mock.patch.object(radio_detect, "probe_configured", side_effect=AssertionError("probed")):
            self.boards.scan()
        self.assertEqual(self.disabled, [])


if __name__ == "__main__":
    unittest.main()
