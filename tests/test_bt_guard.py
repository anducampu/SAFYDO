"""The Bluetooth guard's crash-dump path (backend/services/bt_guard.py)."""

from __future__ import annotations

import socket
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from backend.services import bt_guard as bg

# first bytes of two real packets, 2026-12-23 13:44 (Zero 2W)
REGS = bytes.fromhex("04fff41b034ceb05120000d803200000e000e001000000000032000000000000000000")
MEM = bytes.fromhex("04fff41b03f08603e8000020122000e80641001e14bc0264000e39a0882000c40f200000")
OTHER = bytes.fromhex("04ff021c01")


class Guard(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name) / "btwedge"
        self.reports: list[str] = []
        for name, value in (("DUMP_DIR", self.dir), ("WANT_FULL", self.dir / "want-full-dump")):
            p = mock.patch.object(bg, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.g = bg.BtGuard()
        self.g._report = lambda reason, window=0: self.reports.append(reason)
        self.chip, self.g._mon = socket.socketpair(socket.AF_UNIX, socket.SOCK_DGRAM)
        self.addCleanup(self.chip.close)
        self.addCleanup(self.g._mon.close)

    def send(self, *pkts: bytes) -> None:
        for p in pkts:
            self.chip.send(p)
        self.g._wait(0.05)

    def later(self, secs: float) -> None:
        now = time.monotonic() + secs
        with mock.patch.object(bg.time, "monotonic", lambda: now):
            self.g._check_dump()

    def test_a_dump_starts_the_recovery_at_once_and_only_once(self) -> None:
        self.send(REGS, *[MEM] * 3)
        self.assertEqual(self.reports, [])
        self.send(*[MEM] * 30)
        self.assertEqual(len(self.reports), 1)
        self.assertIn("firmware crashed", self.reports[0])
        self.later(1)
        self.assertFalse(self.dir.exists())  # still coming in
        self.later(5)
        (f,) = self.dir.glob("dump-*.bin")
        self.assertEqual(f.read_bytes(), REGS + MEM * 33)
        self.assertEqual((f.stat().st_mode & 0o777, len(self.reports)), (0o600, 1))

    def test_other_vendor_events_and_strays_are_no_crash(self) -> None:
        self.send(*[OTHER] * 20, MEM, MEM)
        self.later(5)
        self.assertEqual((self.reports, self.dir.exists(), self.g._dump), ([], False, None))

    def test_full_dump_on_request_waits_for_the_end_once(self) -> None:
        self.dir.mkdir()
        bg.WANT_FULL.touch()
        self.send(REGS, *[MEM] * 20)
        self.assertEqual(self.reports, [])
        self.later(5)
        self.assertEqual((len(self.reports), bg.WANT_FULL.exists()), (1, False))

    def test_only_a_crash_during_music_resumes_it(self) -> None:
        lost: list[float] = []
        with mock.patch.object(bg, "WEDGE_FILE", self.dir / "wedge"), mock.patch.object(bg, "RUN_DIR", self.dir), \
                mock.patch.object(bg.subprocess, "run") as run:
            g = bg.BtGuard(on_lost=lost.append)
            g._report("silent")
            g._flowed_at = time.monotonic() - 300
            g._report("silent")
            self.assertEqual(lost, [])
            g._flowed_at = at = time.monotonic() - 9
            g._report("no answer")
            g._report("still no answer")
        self.assertEqual((lost, run.call_count), ([at], 4))

    def test_a_hardware_error_is_still_seen(self) -> None:
        self.send(bytes.fromhex("04100100"))
        self.assertIsNotNone(self.g._hw_error_at)

    def test_keeps_the_newest_files_and_a_bounded_size(self) -> None:
        self.dir.mkdir()
        for i in range(7):
            (self.dir / f"dump-2026010{i}-000000.bin").touch()
        d = bg.CrashDump(0.0)
        with mock.patch.object(bg, "DUMP_MAX_BYTES", 100):
            for _ in range(50):
                d.add(MEM, 1.0)
        self.assertLessEqual(d.size, 100)
        kept = d.save(self.dir)
        names = sorted(p.name for p in self.dir.glob("dump-*.bin"))
        self.assertEqual((len(names), names[-1]), (bg.DUMP_KEEP, kept.name))


if __name__ == "__main__":
    unittest.main()
