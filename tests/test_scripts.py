"""Shell scripts, run for real with stand-ins for the programs that touch the system.

Run from the repo root: python3 -m unittest tests.test_scripts
"""

import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]


class Scripts(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.bin, self.run_dir, self.scripts = self.dir / "bin", self.dir / "run", self.dir / "scripts"
        self.bin.mkdir()
        self.run_dir.mkdir()
        shutil.copytree(ROOT / "scripts", self.scripts)
        self.log = self.dir / "log"
        self.log.write_text("")

    def stub(self, name: str, body: str) -> None:
        for d in (self.bin, self.scripts):
            if d == self.bin or (d / name).exists():
                f = d / name
                f.write_text(f'#!/bin/bash\necho "{name} $*" >> "{self.log}"\n{body}\n')
                f.chmod(0o755)

    def bash(self, text: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PATH": f"{self.bin}:{os.environ['PATH']}", "RUN_DIR": str(self.run_dir)}
        return subprocess.run(["bash", "-c", text], env=env, capture_output=True, text=True, timeout=30, check=False)

    def without_main(self, name: str) -> str:
        """The script's functions, to be called one by one."""
        lines = (self.scripts / name).read_text().splitlines()
        keep = [l for l in lines if l != 'main "$@"' and not l.startswith('[[ "${EUID}" -eq 0 ]] || die')]
        (self.scripts / name).write_text("\n".join(keep) + "\n")
        return f'source "{self.scripts / name}"'


class Hotspot(Scripts):
    def setUp(self) -> None:
        super().setUp()
        self.load = self.without_main("captive_watch.sh") + "; enabled() { :; }; have_uplink() { return 1; }; "
        self.stub("captive_portal.sh", f'rm -rf "{self.run_dir}/captive"')
        self.stub("iw", "")
        self.stub("nmcli", "echo 802-11-wireless")
        up = self.run_dir / "captive"
        up.mkdir()
        (up / "state").write_text("active\n")
        (up / "auto").write_text("")
        (up / "hostapd.conf").write_text("interface=wlan1\n")

    def tick(self) -> str:
        got = self.bash(self.load + "main")
        self.assertEqual(got.returncode, 0, got.stderr)
        return self.log.read_text()

    def test_a_dead_one_is_cleaned_up(self) -> None:
        self.stub("systemctl", "exit 3")
        self.stub("ip", "")
        self.assertNotIn("captive_portal.sh stop", self.tick())  # it may only be starting
        self.assertIn("captive_portal.sh stop", self.tick())
        self.assertFalse((self.run_dir / "captive").exists())

    def test_a_live_one_stays(self) -> None:
        self.stub("systemctl", "exit 0")
        self.stub("ip", 'echo "    inet 192.168.4.1/24 scope global wlan1"')
        for _ in range(3):
            self.assertNotIn("captive_portal.sh stop", self.tick())

    def test_the_longer_wait_is_kept_when_the_stop_is_cut_off(self) -> None:
        self.stub("systemctl", "exit 0")
        self.stub("ip", 'echo "    inet 192.168.4.1/24 scope global wlan1"')
        self.stub("captive_portal.sh", "kill -9 $PPID")  # systemd's time limit
        (self.run_dir / "captive_watch.retry").write_text("1 180\n")
        self.bash(self.load + "main")
        self.assertEqual((self.run_dir / "captive_watch.retry").read_text(), "0 360\n")


class Stick(Scripts):
    def test_the_start_partition_is_passed_over(self) -> None:
        load = self.without_main("usb_automount.sh")
        self.stub("blkid", 'case "$*" in *loop0) echo c12a7328-f81f-11d2-ba4b-00a0c93ec93b ;; *) echo ebd0a0a2 ;; esac')
        # No block devices here: -b is asked of files instead.
        text = (self.scripts / "usb_automount.sh").read_text().replace('-b "$', '-e "$')
        (self.scripts / "usb_automount.sh").write_text(text)
        for name in ("loop0", "loop1"):
            (self.dir / name).write_text("")
        got = self.bash(f'{load}; findmnt() {{ return 1; }}; candidate_partitions() {{ echo {self.dir}/loop0; echo {self.dir}/loop1; }}; '
                        f"pick_device {self.dir}/loop0; pick_device; pick_device {self.dir}/loop1")
        self.assertEqual([Path(p).name for p in got.stdout.split()], ["loop1"] * 3, got.stderr)


class Adapter(Scripts):
    def test_ready_before_bluetoothd(self) -> None:
        line = next(l for l in (ROOT / "scripts/bt_recover.sh").read_text().splitlines() if l.startswith("came_back()"))
        for daemon, up, want in ((3, 1, 0), (0, 1, 1), (0, 0, 0)):
            self.stub("systemctl", f"exit {daemon}")
            got = self.bash(f"hci_present() {{ :; }}; hci_initialised() {{ :; }}; hci_up() {{ return {up}; }}; {line}\ncame_back")
            self.assertEqual(got.returncode, want, (daemon, up))


class Settings(Scripts):
    def test_changed_while_it_installs(self) -> None:
        """The backend writes on while the settings are merged: nothing is lost."""
        live = self.dir / "player.yaml"
        shutil.copy(ROOT / "config/player.yaml", live)
        cmd = [sys.executable, str(ROOT / "scripts/merge_player_config.py"), "--template", str(ROOT / "config/player.yaml"),
               "--live", str(live), "--out", str(live)]
        sys.path.insert(0, str(ROOT / "scripts"))
        self.addCleanup(sys.path.remove, str(ROOT / "scripts"))
        import _yaml_edit

        done = threading.Event()

        def merges() -> None:
            for _ in range(4):
                subprocess.run(cmd, check=True)
            done.set()

        t = threading.Thread(target=merges)
        t.start()
        n = 0
        while not done.is_set():
            n += 1
            _yaml_edit.set_value(live, "audio.volume", n % 100)
            self.assertEqual(yaml.safe_load(live.read_text())["audio"]["volume"], n % 100)
            time.sleep(0.01)
            self.assertEqual(yaml.safe_load(live.read_text())["audio"]["volume"], n % 100)
        t.join()
        self.assertGreater(n, 5)

    def test_no_copy_is_merged(self) -> None:
        for name in ("install.sh", "scripts/deploy.sh"):
            text = (ROOT / name).read_text()
            self.assertRegex(text.split("merge_player_config.py", 1)[1][:300], r'--live "\S*(config/player\.yaml|\$LIVE)"', name)


if __name__ == "__main__":
    unittest.main()
