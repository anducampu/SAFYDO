"""Changing the speaker while the chosen one is slow to answer.

2026-12-27 on the 3 A+: the Go 3 refused, connected by itself 3 s later, and
the page went on naming the speaker the box had fallen back to."""

import threading
import unittest
from types import SimpleNamespace
from unittest import mock

from backend.services import bluetooth as bt
from backend.services import system

A, B = "02:00:00:00:00:0A", "02:00:00:00:00:0B"


class Box(unittest.TestCase):
    """Two paired speakers: B is connected, the user wants A."""

    def setUp(self) -> None:
        self.now = 1000.0
        self.linked = {B}
        self.arrives: float | None = None  # when A connects by itself
        self.status = {"connected": True, "mac": B}
        self.cfg = {"bluetooth.primary_mac": B}
        self.connects = 0
        bt._late_choice, system._other_seen, system._last_reconcile = "", 0, 0.0

        def sleep(s: float) -> None:
            self.now += s

        clock = SimpleNamespace(monotonic=lambda: self.now, sleep=sleep, time=lambda: self.now)
        for target, name, value in (
            (bt, "time", clock), (system, "time", clock),
            (bt, "device_connected", self.connected), (system, "device_connected", self.connected),
            (bt, "_run_script", self.script), (bt, "_cfg_set", self.cfg.__setitem__),
            (system, "cfg_get", self.cfg.get), (system, "switched_off", lambda: False),
            (bt, "_read_bt_status", lambda: dict(self.status)), (bt, "_refresh_bt_status", self.refresh),
            (system, "refresh_bt_status", self.refresh), (system, "_relink_for_volume", lambda _m: False),
            (system, "_bt_reconnect_hook", None),
            (bt, "list_devices", lambda: [{"mac": m, "connected": m in self.linked, "audio": True} for m in (A, B)]),
            (bt, "reconnecting", mock.MagicMock()), (bt.subprocess, "run", self.run_cmd),
            (system.threading, "Thread", self.Now),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    class Now:
        def __init__(self, target, daemon=False) -> None:
            self.start = target

    def connected(self, mac: str) -> bool:
        if self.arrives is not None and self.now >= self.arrives:
            self.linked.add(A)
        return mac.upper() in self.linked

    def script(self, _name: str, mac: str, timeout: int = 0) -> SimpleNamespace:
        self.connects += 1
        ok = self.connected(mac)
        if ok:
            self.status = {"connected": True, "mac": mac}
        return SimpleNamespace(returncode=0 if ok else 1, stderr="" if ok else "isn't answering", stdout="")

    def refresh(self) -> dict:
        mac = self.cfg["bluetooth.primary_mac"]
        self.status = {"connected": self.connected(mac), "mac": mac}
        return dict(self.status)

    def run_cmd(self, cmd: list[str], **_kw) -> SimpleNamespace:
        if cmd[:2] == ["bluetoothctl", "disconnect"]:
            self.linked.discard(cmd[2])
        return SimpleNamespace(returncode=0, stderr="", stdout="")

    def check(self, times: int = 1) -> None:
        for _ in range(times):
            self.now += system._RECONCILE_INTERVAL + 1
            system._reconcile_bt_status(dict(self.status))


class Switch(Box):
    def test_answers_at_once(self) -> None:
        self.linked.add(A)
        self.assertTrue(bt.set_primary(A)["ok"])
        self.assertEqual((self.linked, self.connects), ({A}, 1))

    def test_connects_by_itself_after_the_refusal(self) -> None:
        self.arrives = self.now + 3
        result = bt.set_primary(A)
        self.assertTrue(result["ok"], result)
        self.assertEqual((result["bt"]["mac"], self.linked), (A, {A}))

    def test_stays_away(self) -> None:
        result = bt.set_primary(A)
        self.assertFalse(result["ok"])
        self.assertIn("answering", result["stderr"])
        self.assertEqual(self.linked, {B})  # still something to listen to
        self.assertFalse(bt.switching())

    def test_comes_much_later(self) -> None:
        bt.set_primary(A)
        self.arrives = self.now + 60
        self.check(2)
        self.assertEqual(self.status["mac"], B)
        self.now += 60
        self.check(2)
        self.assertEqual((self.status["mac"], self.linked), (A, {A}))


class Status(Box):
    def test_names_the_speaker_with_the_sound(self) -> None:
        # Nobody chose anything: the name is put right, no speaker is thrown off.
        self.linked.add(A)
        self.cfg["bluetooth.primary_mac"] = A
        self.check()
        self.assertEqual(self.status["mac"], B)  # may be a script half way
        self.check()
        self.assertEqual((self.status["mac"], self.linked), (A, {A, B}))

    def test_left_alone_during_a_switch(self) -> None:
        self.linked.add(A)
        self.cfg["bluetooth.primary_mac"] = A
        busy = threading.Event()
        busy.set()
        with mock.patch.object(bt, "_switching", busy):
            self.check(3)
        self.assertEqual(self.status["mac"], B)


if __name__ == "__main__":
    unittest.main()
