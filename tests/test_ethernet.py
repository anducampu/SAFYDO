"""Wired IP settings: what is accepted, and the way back from a wrong address.

Run from the repo root: python3 -m unittest tests.test_ethernet
"""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from backend.services import ethernet as eth

STATIC = {"mode": "static", "address": "10.1.2.3", "prefix": 24, "gateway": "10.1.2.1", "dns": ["9.9.9.9"]}


class Validate(unittest.TestCase):
    def test_accepted(self) -> None:
        self.assertEqual(eth.validate(STATIC), STATIC)
        self.assertEqual(eth.validate({"mode": "dhcp", "dns": "1.1.1.1; 9.9.9.9"})["dns"], ["1.1.1.1", "9.9.9.9"])
        self.assertIsNone(eth.validate({**STATIC, "gateway": ""})["gateway"])

    def test_refused(self) -> None:
        for wrong in ({"mode": "bridge"}, {**STATIC, "address": "10.1.2.0"}, {**STATIC, "address": "10.1.2.255"},
                      {**STATIC, "address": "127.0.0.1"}, {**STATIC, "address": "nope"}, {**STATIC, "prefix": 31},
                      {**STATIC, "gateway": "10.9.9.1"}, {**STATIC, "gateway": "10.1.2.3"},
                      {**STATIC, "dns": ["a.b"]}, {**STATIC, "dns": ["1.1.1.1"] * 4}):
            with self.assertRaises(ValueError, msg=str(wrong)):
                eth.validate(wrong)


class WayBack(unittest.TestCase):
    """NetworkManager and systemd as two small dicts."""

    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.profile: dict | None = None
        self.timer = False
        state = Path(tmp.name)
        for name, value in {
            "STATE_DIR": state, "PENDING": state / "pending.json", "_available": lambda: True,
            "_eth_iface": lambda: "eth0", "_activate": lambda *a, **k: None,
            "_profile_exists": lambda: self.profile is not None,
            "_read_profile": lambda: self.profile, "_write_profile": lambda cfg: setattr(self, "profile", cfg),
            "_nmcli": self.nmcli, "subprocess": SimpleNamespace(run=self.systemd, CompletedProcess=object),
        }.items():
            patch = mock.patch.object(eth, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def nmcli(self, *args, **_):
        if args[:2] == ("con", "delete"):
            self.profile = None
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    def systemd(self, argv, **_):
        if argv[0] == "systemd-run":
            self.timer = True
        elif argv[1] == "stop":
            self.timer = False
        return SimpleNamespace(returncode=0 if argv[1] != "is-active" or self.timer else 3, stdout="", stderr="")

    def test_kept(self) -> None:
        eth.apply(STATIC)
        self.assertTrue(self.timer)
        eth.confirm()
        self.assertFalse(self.timer)
        self.assertFalse(eth.revert_leftover())
        self.assertEqual(self.profile, STATIC)

    def test_plug_pulled_before_it_was_kept(self) -> None:
        eth.apply(STATIC)
        self.timer = False  # /run is empty after a boot
        self.assertTrue(eth.revert_leftover())
        self.assertIsNone(self.profile)  # NetworkManager's own DHCP again
        self.assertFalse(eth.revert_leftover())

    def test_back_to_the_last_kept_settings(self) -> None:
        self.profile = kept = {**STATIC, "address": "10.1.2.9"}
        eth.apply(STATIC)
        eth.apply({**STATIC, "address": "10.1.2.4"})  # a second try keeps the first way back
        self.timer = False
        self.assertTrue(eth.revert_leftover())
        self.assertEqual(self.profile, kept)

    def test_only_the_backend_restarted(self) -> None:
        eth.apply(STATIC)
        self.assertFalse(eth.revert_leftover())
        self.assertEqual(self.profile, STATIC)
        self.assertEqual(json.loads(eth.PENDING.read_text())["new"], STATIC)


if __name__ == "__main__":
    unittest.main()
