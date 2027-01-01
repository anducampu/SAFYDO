"""Software update: what is offered, what is accepted, and the way back.

Run from the repo root: python3 -m unittest tests.test_updater
"""

from __future__ import annotations

import io
import json
import os
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

from backend.services import updater as up

ROOT = Path(__file__).resolve().parents[1]
SHA = "a" * 40
LOG = "# New\n\n## 2027.1.2\n\n- Two\n\n## 2027.1.1\n\n- One\n- Uno\n\n## 2026.12.23\n\n- Old\n"


def archive(files: dict[str, bytes], extra=()) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tar:
        for name, data in files.items():
            m = tarfile.TarInfo(f"SAFYDO-x/{name}")
            m.size, m.mode = len(data), 0o755 if name.endswith(".sh") else 0o644
            tar.addfile(m, io.BytesIO(data))
        for m in extra:
            tar.addfile(m)
    return buf.getvalue()


GOOD = {f: b"#!/bin/bash\n" for f in up.MUST_HAVE} | {"VERSION": b"2027.1.2\n"}


class Updates(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        (self.root / "opt").mkdir()
        (self.root / "opt/VERSION").write_text("2026.12.23\n")
        self.web = {"/commits/main": SHA.encode(), "/VERSION": b"2027.1.2\n", "/CHANGELOG.md": LOG.encode(), "/tar.gz/": archive(GOOD)}
        self.calls: list[list[str]] = []
        self.u = up.Updater(self.root / "opt", self.root / "state", self.root / "run", self.get, self.run_cmd)

    def get(self, url, limit, accept=""):
        return next(v for k, v in self.web.items() if k in url)

    def run_cmd(self, cmd, **kw):
        self.calls.append(cmd)
        return SimpleNamespace(returncode=0)

    def install(self):
        self.u.start(SHA)
        for _ in range(200):
            if not self.u._lock.locked():
                return
            time.sleep(0.02)
        self.fail("never finished")

    def test_a_download_cut_off_says_so(self):
        import http.client
        import zlib

        for bad in (http.client.IncompleteRead(b"x"), zlib.error("invalid block"), RuntimeError()):
            self.u.check(force=True)
            real = self.u._get

            def get(url, limit, accept="", bad=bad):
                if "/tar.gz/" in url:
                    raise bad
                return real(url, limit, accept)

            self.u._get = get
            self.install()
            self.u._get = real
            self.assertTrue(self.u.status()["error"])
            self.assertIsNone(self.u.status()["phase"])

    def test_versions(self):
        self.assertGreater(up.as_tuple("2026.12.23.2"), up.as_tuple("2026.12.23"))
        self.assertGreater(up.as_tuple("2027.1.10"), up.as_tuple("2027.1.9"))
        self.assertEqual(up.as_tuple("2027.1.2; rm"), ())
        self.assertRegex(up.read_version(ROOT), up.VERSION_RE)
        self.assertEqual(up.news((ROOT / "CHANGELOG.md").read_text(), "2000.1.1")[0]["version"], up.read_version(ROOT))

    def test_news_since_the_installed_version(self):
        got = self.u.check()["latest"]
        self.assertTrue(got["newer"])
        self.assertEqual([(n["version"], n["notes"]) for n in got["news"]], [("2027.1.2", ["Two"]), ("2027.1.1", ["One", "Uno"])])

    def test_same_or_older_is_not_offered(self):
        for v in (b"2026.12.23", b"2026.1.1"):
            self.web["/VERSION"] = v
            self.assertFalse(self.u.check(force=True)["latest"]["newer"])
            with self.assertRaises(up.UpdateError):
                self.u.start(SHA)

    def test_only_what_was_shown(self):
        with self.assertRaises(up.UpdateError):
            self.u.start(SHA)
        self.u.check()
        with self.assertRaises(up.UpdateError):
            self.u.start("b" * 40)

    def test_bad_answers(self):
        for key, bad in (("/commits/main", b"<html>"), ("/VERSION", b"404")):
            keep, self.web[key] = self.web[key], bad
            with self.assertRaises(up.UpdateError):
                self.u.check(force=True)
            self.web[key] = keep

    def test_install_hands_over(self):
        self.u.check()
        self.install()
        self.assertEqual(self.u.status()["phase"], "installing")
        job = json.loads((self.u.dir / "pending.json").read_text())
        self.assertEqual((job["version"], job["from"]), ("2027.1.2", "2026.12.23"))
        self.assertTrue(os.access(self.u.dir / "new/install.sh", os.X_OK))
        self.assertEqual(self.calls[-1], ["systemctl", "start", "--no-block", up.UNIT])
        with self.assertRaises(up.UpdateError):
            self.u.start(SHA)

    def test_hand_over_that_fails_can_be_tried_again(self):
        self.u.check()
        real = self.u._run

        def slow(cmd, **kw):
            if "daemon-reload" in cmd:
                raise subprocess.TimeoutExpired(cmd, 60)
            return real(cmd, **kw)

        self.u._run = slow
        self.install()
        self.assertTrue(self.u.status()["error"])
        self.assertIsNone(self.u.status()["phase"])
        self.u._run = real
        self.install()
        self.assertEqual(self.u.status()["phase"], "installing")

    def test_bad_downloads_change_nothing(self):
        link = tarfile.TarInfo("SAFYDO-x/link")
        link.type, link.linkname = tarfile.SYMTYPE, "/etc/passwd"
        out = tarfile.TarInfo("SAFYDO-x/../../evil")
        bad = {"link": archive(GOOD, [link]), "outside": archive(GOOD, [out]), "cut": archive(GOOD)[:-30], "junk": b"x" * 99,
               "other version": archive(GOOD | {"VERSION": b"2027.1.3"}),
               "no page": archive({k: v for k, v in GOOD.items() if "dist" not in k})}
        self.u.check()
        for name, data in bad.items():
            with self.subTest(name):
                self.web["/tar.gz/"] = data
                self.install()
                self.assertTrue(self.u.status()["error"])
                self.assertIsNone(self.u.status()["phase"])
                self.assertFalse((self.u.dir / "new").exists() or (self.u.dir / "pending.json").exists())
        self.assertFalse(any("systemctl" in c for c in self.calls))


class Script(unittest.TestCase):
    """scripts/self_update.sh with stand-ins for the installer, curl and systemctl."""

    def run_it(self, new_ok=True, old_ok=True, installer=0, tries=0, going_back=False):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            for name, version, code in (("new", "2", installer), ("previous", "1", 0)):
                (t / "u" / name).mkdir(parents=True)
                (t / "u" / name / "install.sh").write_text(f'echo {version} > {t}/runs\necho {version} >> {t}/order\nexit {code}\n')
            (t / "bin").mkdir()
            answers = {"1": old_ok, "2": new_ok}
            ok = " ".join(v for v, good in answers.items() if good) or "none"
            (t / "bin/curl").write_text(
                f'#!/bin/bash\nif [[ "$*" == */api/health* ]]; then v=$(cat {t}/runs); [[ " {ok} " == *" $v "* ]] && echo "{{\\"version\\":\\"$v\\"}}"; elif [[ "$*" == */play/resume* ]]; then echo resume >> {t}/order; else echo -n 200; fi\n')
            (t / "bin/systemctl").write_text("#!/bin/bash\nexit 0\n")
            for f in ("curl", "systemctl"):
                (t / "bin" / f).chmod(0o755)
            (t / "u/pending.json").write_text(json.dumps({"version": "2", "from": "1", "mpv": True, "playing": True}))
            if tries:
                (t / "u/tries").write_text(str(tries))
            if going_back:
                (t / "u/going-back").touch()
            env = dict(os.environ, PATH=f"{t}/bin:{os.environ['PATH']}", UPDATE_DIR=f"{t}/u", RUN_DIR=f"{t}/run",
                       INSTALL_DIR=f"{t}/opt", HEALTH_S="1")
            subprocess.run(["bash", str(ROOT / "scripts/self_update.sh")], env=env, capture_output=True, timeout=30, check=False)
            self.assertFalse((t / "u/pending.json").exists() or (t / "u/new").exists() or (t / "u/tries").exists())
            return json.loads((t / "u/last.json").read_text())["result"], (t / "order").read_text().split()

    def test_good(self):
        self.assertEqual(self.run_it(), ("ok", ["2"]))

    def test_new_one_does_not_answer(self):
        self.assertEqual(self.run_it(new_ok=False), ("back", ["2", "1", "resume"]))

    def test_installer_fails(self):
        self.assertEqual(self.run_it(installer=1), ("back", ["2", "1", "resume"]))

    def test_power_cut_goes_on_once_then_back(self):
        self.assertEqual(self.run_it(tries=1), ("ok", ["2", "resume"]))
        self.assertEqual(self.run_it(tries=2), ("back", ["1", "resume"]))
        self.assertEqual(self.run_it(tries=1, going_back=True), ("back", ["1", "resume"]))

    def test_nothing_works(self):
        self.assertEqual(self.run_it(new_ok=False, old_ok=False), ("broken", ["2", "1"]))


if __name__ == "__main__":
    unittest.main()
