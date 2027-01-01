"""HTTPS (scripts/web_tls.sh): the box's own CA, what it may sign, when it renews."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SCRIPT = ROOT / "scripts/web_tls.sh"


@unittest.skipUnless(shutil.which("openssl"), "openssl is needed")
class WebTls(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.nginx, self.tls, bin_ = self.dir / "nginx", self.dir / "state/tls", self.dir / "bin"
        self.nginx.mkdir()
        bin_.mkdir()
        self.config = self.dir / "player.yaml"
        self.config.write_text("https:\n  enabled: false\n")
        for name in ("nginx", "systemctl"):  # never this machine's own
            (bin_ / name).write_text(f'#!/bin/sh\necho "{name} $*" >> {self.dir}/calls\n[ ! -e {self.dir}/{name}.fails ]\n')
            (bin_ / name).chmod(0o755)
        self.env = {
            **os.environ, "PATH": f"{bin_}:{os.environ['PATH']}", "SAFYDO_NGINX_DIR": str(self.nginx),
            "SAFYDO_TLS_DIR": str(self.tls), "PLAYER_CONFIG": str(self.config),
            "SAFYDO_TLS_NAME": "kitchen", "SAFYDO_TLS_IPS": "10.0.0.20 8.8.8.8",
        }

    def run_it(self, command, ok=True, **env):
        p = subprocess.run([str(SCRIPT), command], env={**self.env, **env}, capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode == 0, ok, p.stderr)
        return p

    def ssl(self, *args, ok=True):
        p = subprocess.run(["openssl", *map(str, args)], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode == 0, ok, p.stdout + p.stderr)
        return p.stdout + p.stderr

    def bytes_of(self, name):
        return (self.tls / name).read_bytes()

    def test_on_and_off(self):
        st = json.loads(self.run_it("enable").stdout)
        self.assertEqual((st["enabled"], st["login"], st["host"]), (True, False, "kitchen.local"))
        self.assertRegex(st["ca_fingerprint"], r"^([0-9A-F]{2}:){31}[0-9A-F]{2}$")
        self.assertIn("enabled: true", self.config.read_text())
        text = self.ssl("x509", "-in", self.tls / "server.crt", "-noout", "-text")
        for want in ("DNS:kitchen.local", "IP Address:10.0.0.20", "IP Address:192.168.4.1", "TLS Web Server Authentication"):
            self.assertIn(want, text)
        self.assertNotIn("8.8.8.8", text)
        self.ssl("verify", "-CAfile", self.tls / "ca.crt", "-verify_hostname", "kitchen.local", self.tls / "server.crt")
        self.ssl("verify", "-CAfile", self.tls / "ca.crt", "-verify_ip", "10.0.0.20", self.tls / "server.crt")
        # Valid since yesterday: a phone's clock may be behind.
        self.ssl("verify", "-attime", int(__import__("time").time()) - 3600, "-CAfile", self.tls / "ca.crt", self.tls / "server.crt")
        # The keys stay private; the public half is the CA certificate alone.
        for key in ("ca.key", "server.key"):
            self.assertEqual((self.tls / key).stat().st_mode & 0o077, 0)
        self.assertEqual(self.tls.stat().st_mode & 0o777, 0o700)
        self.assertEqual((self.nginx / "safydo-ca.crt").read_bytes(), self.bytes_of("ca.crt"))
        self.assertNotIn(b"PRIVATE", self.bytes_of("ca.crt"))
        self.assertEqual([p.name for p in self.tls.iterdir() if p.name.startswith(".")], [])

        ca = self.bytes_of("ca.crt")
        self.assertFalse(json.loads(self.run_it("disable").stdout)["enabled"])
        self.assertEqual(list(self.nginx.iterdir()), [])
        self.run_it("enable")
        self.assertEqual(self.bytes_of("ca.crt"), ca, "devices keep the CA they installed")

    def test_ca_signs_only_home_names(self):
        self.run_it("enable")
        w = self.dir
        for san, ok in (("DNS:other.local", True), ("IP:10.1.2.3", True), ("DNS:bank.com", False), ("IP:8.8.8.8", False)):
            (w / "ext").write_text(f"subjectAltName={san}\n")
            self.ssl("req", "-new", "-newkey", "ec", "-pkeyopt", "ec_paramgen_curve:P-256", "-nodes", "-keyout", w / "k",
                     "-subj", "/O=x", "-out", w / "csr")
            self.ssl("x509", "-req", "-in", w / "csr", "-CA", self.tls / "ca.crt", "-CAkey", self.tls / "ca.key",
                     "-CAcreateserial", "-extfile", w / "ext", "-out", w / "crt")
            out = self.ssl("verify", "-CAfile", self.tls / "ca.crt", w / "crt", ok=ok)
            if not ok:
                self.assertIn("permitted subtree violation", out)

    def test_refresh(self):
        self.run_it("refresh")
        self.assertFalse(self.tls.exists(), "off: nothing is made")
        self.run_it("enable")
        ca, crt = self.bytes_of("ca.crt"), self.bytes_of("server.crt")
        self.run_it("refresh")
        self.run_it("refresh", SAFYDO_TLS_IPS="")  # no network for a moment
        self.assertEqual(self.bytes_of("server.crt"), crt)
        for env in ({"SAFYDO_TLS_IPS": "10.0.0.55"}, {"SAFYDO_TLS_NAME": "attic"}):
            self.run_it("refresh", **env)
            self.assertNotEqual(self.bytes_of("server.crt"), crt)
            self.assertEqual(self.bytes_of("ca.crt"), ca)
            crt = self.bytes_of("server.crt")
        self.assertIn(b"BEGIN", crt)
        # A key that doesn't belong to its certificate (power cut) is replaced.
        shutil.copy(self.tls / "ca.key", self.tls / "server.key")
        self.run_it("refresh", SAFYDO_TLS_NAME="attic")
        self.assertNotEqual(self.bytes_of("server.crt"), crt)

    def test_nginx_refuses(self):
        (self.dir / "nginx.fails").touch()
        self.run_it("enable", ok=False)
        self.assertFalse((self.nginx / "safydo-tls.conf").exists())
        self.assertIn("enabled: false", self.config.read_text())

    def test_apply_follows_the_config(self):
        self.run_it("apply")
        self.assertEqual(list(self.nginx.iterdir()), [])
        self.config.write_text("https:\n  enabled: true\n")
        self.run_it("apply")
        self.assertTrue((self.nginx / "safydo-tls.conf").exists())
        self.config.write_text("https:\n  enabled: false\n")
        self.run_it("apply")
        self.assertFalse((self.nginx / "safydo-tls.conf").exists())


if __name__ == "__main__":
    unittest.main()
