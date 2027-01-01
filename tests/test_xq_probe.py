"""Playback that falls behind: whose fault it is, and what is done about it.

Run from the repo root: python3 -m unittest tests.test_xq_probe
"""

from __future__ import annotations

import contextlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from backend.services import xq_probe as xq

MAC = "02:00:00:00:00:01"


class Mpv:
    socket_path = "/nonexistent"

    def __init__(self) -> None:
        self.pos, self.reloads = 0.0, 0
        self.props = {"core-idle": False, "pause": False, "path": "http://radio.example/a", "demuxer-cache-duration": 30}

    def available(self) -> bool:
        return True

    def get_property_safe(self, name, default=None):
        return self.pos if name == "time-pos" else self.props.get(name, default)

    def command(self, *_):
        self.reloads += 1


class Probe(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.status = Path(tmp.name) / "bt.json"
        self.bt(codec="SBC-XQ")
        self.now, self.channels, self.scripts = 1000.0, 79, []
        self.mpv, self.resumed, self.controller = Mpv(), [], True
        for name, value in {
            "BT_STATUS_FILE": self.status, "afh_channels": lambda _: self.channels, "switched_off": lambda: False,
            "reconnecting": contextlib.nullcontext,
        }.items():
            self.patch(mock.patch.object(xq, name, value))
        self.patch(mock.patch.object(xq.time, "monotonic", lambda: self.now))
        self.patch(mock.patch.object(xq.time, "sleep", lambda s: None))
        self.patch(mock.patch.object(xq.subprocess, "run", lambda argv, **k: self.scripts.append(argv)))
        self.patch(mock.patch("builtins.print"))
        self.p = xq.XqProbe(self.mpv, lambda: self.resumed.append(1), lambda: self.controller)
        self.p.underruns.connected = True

    def patch(self, p) -> None:
        p.start()
        self.addCleanup(p.stop)

    def bt(self, **kw) -> None:
        self.status.write_text(json.dumps({"connected": True, "mac": MAC, **kw}))

    def play(self, seconds: int, pace: float = 1.0, dry_every: int = 0) -> None:
        for i in range(seconds):
            self.now += 1
            self.mpv.pos += pace
            if dry_every and i % dry_every == 0:
                self.p.underruns.count += 1
            self.p.tick()

    def did(self) -> list[str]:
        return [next((a for a in argv if a.startswith("--") or a == "disconnect" or "bt_connect" in a), "") for argv in self.scripts]

    def test_healthy(self) -> None:
        self.play(300)
        self.assertEqual((self.mpv.reloads, self.scripts), (0, []))

    def test_slow_speaker_loses_xq_after_a_reload(self) -> None:
        self.play(60, 0.87)
        self.assertEqual((self.mpv.reloads, self.scripts), (1, []))
        self.play(60, 0.87)
        self.assertEqual(self.did(), ["--deny-xq"])
        self.assertEqual(len(self.resumed), 1)

    def test_our_own_underruns_never_cost_xq(self) -> None:
        self.play(200, 0.87, dry_every=5)
        self.assertNotIn("--deny-xq", self.did())
        self.assertIn("disconnect", self.did())
        self.play(600, 0.87, dry_every=5)  # both cooldowns hold
        self.assertLessEqual(self.mpv.reloads, 2)
        self.assertEqual(self.did().count("disconnect"), 1)

    def test_crowded_band_is_left_alone(self) -> None:
        self.channels = 30
        self.play(300, 0.85)
        self.assertEqual((self.mpv.reloads, self.scripts), (0, []))

    def test_stuck_output_is_reloaded_soon(self) -> None:
        self.play(20)
        self.play(20, 0.1)
        self.assertEqual(self.mpv.reloads, 1)

    def test_dead_controller_is_not_judged(self) -> None:
        self.controller = False
        self.play(200, 0.1)
        self.assertEqual((self.mpv.reloads, self.scripts), (0, []))

    def test_starving_network_is_not_judged(self) -> None:
        self.mpv.props["demuxer-cache-duration"] = 0.5
        self.play(200, 0.5)
        self.assertEqual((self.mpv.reloads, self.scripts), (0, []))

    def test_wrong_verdict_is_lifted(self) -> None:
        self.bt(codec="SBC", xq_denied=True)
        self.play(300, 0.9, dry_every=5)
        self.assertEqual(self.did().count("--allow-xq"), 1)


if __name__ == "__main__":
    unittest.main()
