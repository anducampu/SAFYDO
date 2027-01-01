"""The web API as a whole: the real backend/main.py with its startup code, in a
sandbox (tests/api_sandbox.py), against a real mpv that makes no sound.

Needs FastAPI + httpx, so it skips on a plain Python. scripts/check.sh runs it
with the library versions of both Raspberry Pi OS releases.

Run from the repo root: python3 -m unittest tests.test_api
"""

from __future__ import annotations

import atexit
import io
import json
import os
import re
import shutil
import sys
import time
import traceback
import unittest
import zipfile
from concurrent.futures import ThreadPoolExecutor
from unittest import mock

try:
    import httpx  # noqa: F401
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None

from tests.api_sandbox import Sandbox

# Tested on their own, or (backup/undo) waits 40 s for systemd.
NOT_BLIND = {("POST", "/api/backup/undo"), ("POST", "/api/system/reboot"), ("POST", "/api/system/shutdown")}


@unittest.skipIf(TestClient is None, "needs fastapi and httpx (scripts/check.sh has them)")
@unittest.skipIf(os.geteuid() == 0, "never as root: this is for a developer's PC")
class Api(unittest.TestCase):
    """One backend for all tests: starting it is the slow part."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.box = Sandbox()
        if not cls.box.start_mpv():
            raise unittest.SkipTest("needs mpv")
        for name in [m for m in sys.modules if m == "backend" or m.startswith("backend.")]:
            del sys.modules[name]
        sys.path.insert(0, str(cls.box.root / "opt"))
        cls.box.arm()
        import backend.main as main

        assert str(cls.box.root) in main.__file__, main.__file__
        cls.main = main
        cls.crashes: list[str] = []

        @main.app.middleware("http")
        async def note(request, call_next):
            try:
                return await call_next(request)
            except Exception:
                cls.crashes.append(f"{request.method} {request.url.path}\n{traceback.format_exc()}")
                raise

        cls.ctx = TestClient(main.app, raise_server_exceptions=False)
        cls.client = cls.ctx.__enter__()

    @classmethod
    def tearDownClass(cls) -> None:
        try:
            cls.ctx.__exit__(None, None, None)
        finally:
            cls.box.mpv.stdin and cls.box.mpv.stdin.close()
            cls.main.get_player().mpv.command("quit")
            cls.box.mpv.wait(10)
            # At the very end: the backend's threads still read their settings.
            atexit.register(shutil.rmtree, cls.box.root, ignore_errors=True)

    def call(self, method: str, path: str, expect: int = 200, **kw):
        reply = self.client.request(method, path, **kw)
        self.assertEqual(reply.status_code, expect, f"{method} {path}: {reply.text[:600]}")
        return reply.json() if "json" in reply.headers.get("content-type", "") else reply

    def wait(self, what, seconds: float = 6.0):
        end = time.monotonic() + seconds
        while time.monotonic() < end:
            value = what()
            if value:
                return value
            time.sleep(0.1)
        self.fail("did not happen in time")

    def both_ways(self):
        """The system's programs all fail, then all work without a word."""
        try:
            for answer in ("/bin/false", "/bin/true"):
                self.box.answer = answer
                yield answer
        finally:
            self.box.answer = "/bin/false"

    def routes(self):
        for route in self.main.app.routes:
            for method in sorted(getattr(route, "methods", None) or ()):
                if route.path.startswith(("/api", "/health")) and method != "HEAD":
                    yield method, route.path, bool(route.dependant.body_params or route.dependant.request_param_name)

    # --- every route, once ------------------------------------------------
    def fire(self, calls: list[tuple]) -> None:
        """All of them, several at a time like open pages do; a crash fails."""
        self.crashes.clear()
        took = []

        def one(call) -> None:
            start = time.monotonic()
            method, url, kw = call
            self.client.request(method, url, **kw)
            took.append((round(time.monotonic() - start, 1), method, url))

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(one, calls))
        if os.environ.get("SLOW"):
            print(*sorted(set(took), reverse=True)[:12], sep="\n")
        short = {c.split("\n")[0]: c for c in self.crashes}
        self.assertEqual(sorted(short), [], "\n\n".join(c[:80] + "\n" + c[-1200:] for c in short.values()))

    def test_every_read(self) -> None:
        calls = []
        for method, path, _ in self.routes():
            if method == "GET":
                url = re.sub(r"\{\w+\}", "nothing-here", path)
                calls.append((method, url + ("?source=usb" if "/files/" in url else ""), {}))
        for _ in self.both_ways():
            self.fire(calls)

    def test_every_write_with_nonsense(self) -> None:
        """Wrong input is refused (4xx) or fails with a reason, never a crash."""
        bodies = [{}, {"nonsense": 1}, [], {k: None for k in ("enabled", "mac", "name", "url", "on")}]
        calls = []
        for method, path, takes_body in self.routes():
            if method == "GET" or (method, path) in NOT_BLIND:
                continue
            url = re.sub(r"\{\w*khz\}", "93500", path)
            url = re.sub(r"\{\w+\}", "nothing-here", url)
            calls += [(method, url, {"json": b}) for b in bodies] if takes_body else [(method, url, {})]
        for _ in self.both_ways():
            self.fire(calls)
        self.call("GET", "/api/health")

    # --- who may ----------------------------------------------------------
    def test_other_sites_are_refused(self) -> None:
        for headers in ({"Origin": "http://evil.example"}, {"Sec-Fetch-Site": "cross-site"}):
            self.call("POST", "/api/system/shutdown", 403, headers=headers)
        self.call("PUT", "/api/mute", json={"muted": False}, headers={"Origin": "http://testserver"})

    # --- the status page --------------------------------------------------
    def test_live_status(self) -> None:
        with self.client.websocket_connect("/ws/status") as ws:
            first = json.loads(ws.receive_text())
            self.assertIn("hostname", first)
            kinds = set()
            for _ in range(40):
                kinds.add(json.loads(ws.receive_text()).get("type", "status"))
            self.assertIn("status", kinds)

    # --- music ------------------------------------------------------------
    def test_folder(self) -> None:
        from backend.services import outputs

        for name, value in (("wanted_device", "null"), ("device_matches", True)):  # a wired output that is there
            patch = mock.patch.object(outputs, name, return_value=value)
            patch.start()
            self.addCleanup(patch.stop)
        patch = mock.patch("backend.services.player.verify_audio", return_value={"ok": True, "failures": []})
        patch.start()
        self.addCleanup(patch.stop)
        self.call("POST", "/api/play/folder", json={"path": "Album one", "source": "usb"})
        mpv = self.main.get_player().mpv
        self.wait(lambda: str(mpv.get_property_safe("path") or "").endswith("01 Song.wav"))
        self.call("POST", "/api/transport/next")
        self.wait(lambda: str(mpv.get_property_safe("path") or "").endswith("02 Song.wav"))
        self.call("POST", "/api/transport/pause")
        self.assertTrue(mpv.get_property_safe("pause"))
        self.call("POST", "/api/transport/resume")
        self.wait(lambda: mpv.get_property_safe("seekable") and mpv.get_property_safe("duration"))
        self.call("POST", "/api/transport/seek", json={"position": 12})
        self.wait(lambda: (mpv.get_property_safe("time-pos") or 0) >= 12)
        self.call("PUT", "/api/volume", json={"level": 33})
        self.assertEqual(round(mpv.get_property_safe("volume")), 33)
        self.call("POST", "/api/transport/stop")
        self.wait(lambda: mpv.get_property_safe("idle-active"))
        self.call("POST", "/api/play/resume")
        self.wait(lambda: str(mpv.get_property_safe("path") or "").endswith("02 Song.wav"))
        self.call("POST", "/api/transport/stop")

    def test_no_way_out_of_the_drive(self) -> None:
        for path in ("../state", "/etc", "Album one/../../state"):
            reply = self.client.get("/api/files/browse", params={"source": "usb", "path": path})
            self.assertIn(reply.status_code, (400, 403, 404), path)
        self.assertGreaterEqual(self.client.post("/api/play/file", json={"path": "/etc/passwd"}).status_code, 400)

    # --- lists and settings -----------------------------------------------
    def test_stations(self) -> None:
        before = self.call("GET", "/api/streams?all=true")
        made = self.call("POST", "/api/streams", json={"name": "Tést", "url": "http://radio.example/a.mp3", "genre": "Jazz"})
        sid = made["id"]
        self.assertTrue(self.call("POST", f"/api/streams/{sid}/favorite", json={"favorite": True})["favorite"])
        self.call("PATCH", f"/api/streams/{sid}", json={"color": "#112233"})
        self.assertEqual(self.call("GET", f"/api/streams/{sid}")["color"], "#112233")
        self.call("PATCH", f"/api/streams/{sid}", json={"color": ""})
        self.assertNotIn("color", self.call("GET", f"/api/streams/{sid}"))
        self.call("DELETE", f"/api/streams/{sid}")
        self.assertEqual(self.call("GET", "/api/streams?all=true"), before)

    def test_alarm(self) -> None:
        made = self.call("POST", "/api/alarms", json={
            "name": "Up", "time": "07:30", "days": [0, 1], "enabled": True, "source": {"type": "chime"}})
        alarms = made["alarms"]
        self.assertEqual(len(alarms), 1)
        self.call("DELETE", f"/api/alarms/{alarms[0]['id']}")
        self.assertEqual(self.call("GET", "/api/timers")["alarms"], [])

    def test_config(self) -> None:
        now = self.call("GET", "/api/config")
        self.call("PUT", "/api/config", json={"panel_order": ["files", "links", "stations", "radio"]})
        self.assertEqual(self.call("GET", "/api/config")["panel_order"][0], "files")
        self.call("PUT", "/api/config", 400, json={"panel_order": ["nope"]})
        self.call("PUT", "/api/config", json={"panel_order": now["panel_order"]})

    def test_backup(self) -> None:
        reply = self.client.get("/api/backup/file")
        self.assertEqual(reply.status_code, 200, reply.text[:300])
        self.assertTrue(zipfile.ZipFile(io.BytesIO(reply.content)).namelist())
        self.call("POST", "/api/backup/check", content=reply.content)
        self.call("POST", "/api/backup/check", 400, content=b"not a zip")

    # --- power ------------------------------------------------------------
    def test_shutdown_runs_the_script(self) -> None:
        self.box.commands.clear()
        self.client.post("/api/system/shutdown")
        self.wait(lambda: any("safe_shutdown.sh" in " ".join(c) for c in self.box.commands))

    def test_songs(self) -> None:
        song = {"title": "Queen - Radio Ga Ga", "station": "Heart 80s"}
        self.assertEqual(self.client.post("/api/songs/like", json=song).status_code, 200)
        self.assertEqual([s["title"] for s in self.client.get("/api/songs").json()["liked"]], [song["title"]])
        self.assertEqual(self.client.post("/api/songs/like", json={"title": " "}).status_code, 400)
        self.assertEqual(self.client.post("/api/songs/like", json={**song, "liked": False}).status_code, 200)
        self.assertEqual(self.client.get("/api/songs").json()["liked"], [])


if __name__ == "__main__":
    unittest.main()
