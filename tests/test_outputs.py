"""Outputs that come and go: the route, the balance, and the relay to the cards.

Run from the repo root: python3 -m unittest tests.test_outputs
"""

from __future__ import annotations

import importlib.util
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from backend.services import audio_verify, outputs, wired

CARD = "plughw:CARD=HIFI,DEV=0"


class Mpv:
    busy = False
    device = f"alsa/{CARD}"

    def available(self) -> bool:
        return True

    def get_property_safe(self, name, default=None):
        if self.busy:
            raise TimeoutError("mpv is busy")  # as MpvClient does: not an MpvError
        return {"idle-active": False, "pause": False, "audio-device": self.device, "current-ao": "alsa"}.get(name, default)

    def set_volume(self, level) -> None:
        if self.busy:
            raise TimeoutError
        self.volume = level


class Route(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        run = Path(tmp.name)
        self.mpv, self.cards, self.restarts, self.resumed = Mpv(), [CARD], [], []
        self.cfg = {"bluetooth.primary_mac": "02:00:00:00:00:01"}
        self.bus = {"there": True, "Volume": 0x7F7F, "SoftVolume": True}

        def restart(_mpv, **_):
            self.restarts.append(1)
            self.mpv.device = "alsa/bluealsa:DEV=02:00:00:00:00:01"
            return True

        def get(_path, _iface, prop, bus_name=""):
            if not self.bus["there"]:
                raise OSError("no such object")
            return self.bus[prop]

        for target, name, value in (
            (wired, "RUN", run), (wired, "SINKS_FILE", run / "sinks"), (wired, "FMTX_MARK", run / "fm"),
            (wired, "sinks", lambda _: list(self.cards)), (outputs, "RUN", run),
            (outputs, "wanted_device", lambda _: f"alsa/{CARD}" if self.cards else None),
            (audio_verify, "restart_mpv_service", restart),
            (outputs.dbus_bluez, "available", lambda: True), (outputs.dbus_bluez, "get_property", get),
            (outputs.dbus_bluez, "set_property",
             lambda p, i, prop, s, v, bus_name="": self.bus.__setitem__(prop, v)),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        silent = mock.patch("builtins.print")
        silent.start()
        self.addCleanup(silent.stop)
        self.player = SimpleNamespace(
            mpv=self.mpv, stopped_at=0.0, enforce_mute=lambda: None, note_spot=lambda: None, main_on_speaker=lambda: False,
            desired_mpv_volume=lambda: 40, resume_last=lambda: self.resumed.append(1))
        service = mock.Mock(listening=None)
        self.o = outputs.Outputs(self.player, service, service, service, self.cfg.get, self.cfg.__setitem__)

    def checks(self, n: int) -> None:
        for _ in range(n):
            try:
                self.o.check()
            except OSError:
                pass  # the watcher logs it and goes on

    def pull_the_last_card(self, busy: bool) -> None:
        self.checks(2)
        self.cards.clear()
        self.mpv.busy = busy
        self.checks(1)
        self.mpv.busy = False
        self.checks(10)
        self.assertEqual((len(self.restarts), len(self.resumed)), (1, 1))

    def test_last_card_pulled_out(self) -> None:
        self.pull_the_last_card(busy=False)

    def test_last_card_pulled_out_while_mpv_is_busy(self) -> None:
        self.pull_the_last_card(busy=True)

    def test_a_restart_that_failed_is_tried_again(self) -> None:
        self.checks(2)
        self.cards.clear()
        with mock.patch.object(audio_verify, "restart_mpv_service", side_effect=OSError("busy")):
            self.checks(1)
        self.checks(5)
        self.assertEqual(len(self.restarts), 1)

    def test_balance_after_a_reconnect(self) -> None:
        self.cards.clear()
        self.cfg["outputs.bt_pan"] = "-50"
        self.checks(2)
        wanted = self.bus["Volume"]
        self.assertNotEqual(wanted, 0x7F7F)
        self.bus["there"] = False
        self.checks(3)
        self.bus.update(there=True, Volume=0x7F7F)
        self.checks(2)
        self.assertEqual(self.bus["Volume"], wanted)

    def test_volume_after_the_transmitter_when_mpv_was_busy(self) -> None:
        with mock.patch.object(outputs.main_volume, "split", return_value=True):
            self.o.apply_main()
        self.assertEqual(self.mpv.volume, 100)
        self.mpv.busy = True
        self.o.apply_main()
        self.mpv.busy = False
        self.o.apply_main()
        self.assertEqual(self.mpv.volume, 40)


class Pcm:
    """A card that plays in real time, until it is pulled out or hangs."""

    def __init__(self, clock) -> None:
        self.clock, self.held, self.at = clock, 0.0, clock()
        self.gone = self.hung = self.closed = False

    def _play(self) -> None:
        now = self.clock()
        if not self.hung:
            self.held = max(0.0, self.held - (now - self.at) * 48000)
        self.at = now

    def write(self, data: bytes, frame: int) -> int:
        assert not self.closed
        if self.gone:
            raise OSError("No such device")
        self._play()
        n = min(len(data) // frame, int(1440 - self.held))
        self.held += n
        return n

    def delay(self) -> int:
        assert not self.closed, "libasound aborts the process here"
        self._play()
        return int(self.held)

    def reset(self) -> None:
        self.held = 0.0

    def close(self) -> None:
        self.closed = True


class Relay(unittest.TestCase):
    def setUp(self) -> None:
        spec = importlib.util.spec_from_file_location(
            "codec_tap", Path(__file__).resolve().parents[1] / "scripts" / "codec_tap.py")
        self.tap = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.tap)
        self.now, self.cards = 100.0, {}
        self.wanted = ["usb", "zero"]

        def pcm(name, *_):
            if name in self.cards and self.cards[name].gone:
                raise OSError("No such device")
            self.cards[name] = Pcm(lambda: self.now)
            return self.cards[name]

        for name, value in (("Pcm", pcm), ("read_sinks", lambda: self.wanted), ("read_target_ms", lambda _: 0.0),
                            ("is_hdmi", lambda _: False), ("log", lambda _: None)):
            setattr(self.tap, name, value)
        self.sinks = self.tap.Sinks(48000, 2, 2, 4)

    def play(self, seconds: float) -> None:
        for i in range(int(seconds * 100)):
            self.now += 0.01
            if i % 100 == 0:
                self.sinks.refresh(self.now)
            self.sinks.feed(bytes(6000 * 4) if i % 12.5 < 1 else b"", self.now)

    def test_leader_pulled_out(self) -> None:
        self.play(5)
        self.assertIsNotNone(self.sinks.relays["zero"].leader)
        self.cards["usb"].gone = True
        self.play(5)
        self.assertEqual(list(self.sinks.relays), ["zero"])
        self.assertTrue(self.sinks.relays["zero"].started)

    def test_leader_closed_in_the_same_pass(self) -> None:
        self.play(5)
        self.cards["usb"].gone = True
        self.sinks.feed(bytes(48000), self.now)
        self.assertIsNone(self.sinks.relays["zero"].leader)

    def test_a_hung_card_holds_no_memory(self) -> None:
        self.play(5)
        self.cards["zero"].hung = True
        most = 0
        for _ in range(20):
            self.play(3)
            most = max([most] + [len(r.buf) for r in self.sinks.relays.values()])
        self.assertLess(most, 5 * 48000 * 4)
        self.assertTrue(self.sinks.relays["usb"].started)


if __name__ == "__main__":
    unittest.main()
