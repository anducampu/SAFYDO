"""The title follows the song: a real mpv on a station that changes its title.

mpv never announced the second title when nothing was kept behind playback,
which is what "rewind off" used to set."""

import http.server
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
import unittest
from unittest import mock

from backend.services.mpv import MpvClient
from backend.services.player import PlayerService

METAINT = 2000
CHANGE_S = 5  # the title changes this far into the stream


class Station(http.server.BaseHTTPRequestHandler):
    audio = b""
    rate = 0.0

    def log_message(self, *args) -> None:
        pass

    def do_GET(self) -> None:
        self.send_response(200)
        for k, v in (("Content-Type", "audio/aac"), ("icy-name", "Test"), ("icy-metaint", str(METAINT))):
            self.send_header(k, v)
        self.end_headers()
        start, sent = time.monotonic(), 0
        try:
            while time.monotonic() - start < 40:
                if sent / self.rate > time.monotonic() - start + 2:
                    time.sleep(0.05)
                    continue
                song = "First" if sent / self.rate < CHANGE_S else "Second"
                at = sent % len(self.audio)
                meta = f"StreamTitle='Artist - {song}';StreamUrl='';".encode()
                meta += b"\0" * (-len(meta) % 16)
                self.wfile.write((self.audio * 2)[at:at + METAINT] + bytes([len(meta) // 16]) + meta)
                sent += METAINT
        except OSError:
            pass


@unittest.skipUnless(shutil.which("mpv") and shutil.which("ffmpeg"), "needs mpv and ffmpeg")
class Titles(unittest.TestCase):
    def setUp(self) -> None:
        Station.audio = subprocess.run(
            ["ffmpeg", "-nostdin", "-v", "error", "-f", "lavfi", "-i", "sine=440:d=10", "-ac", "2",
             "-b:a", "48k", "-c:a", "aac", "-f", "adts", "-"], stdout=subprocess.PIPE, check=True).stdout
        Station.rate = len(Station.audio) / 10
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Station)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}/radio"

        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sock = os.path.join(tmp.name, "mpv.sock")
        proc = subprocess.Popen(
            ["mpv", "--no-config", "--no-video", "--ao=null", "--idle=yes", "--keep-open=yes", "--cache=yes",
             "--demuxer-donate-buffer=no", "--cache-secs=60", "--audio-buffer=0.5", f"--input-ipc-server={sock}"],
            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(proc.wait)
        self.addCleanup(proc.kill)
        self.mpv = MpvClient(sock)
        self.addCleanup(self.mpv._close)
        self.assertTrue(self.mpv.wait_available(10, 0.1))

    def test_rewind_off(self) -> None:
        p = object.__new__(PlayerService)
        p._cfg_get, p.mpv = {"audio.rewind_minutes": 0}.get, self.mpv
        p._rewind_path, p._rewind_bps, p._rewind_source = None, 0.0, "fallback"
        p._rewind_budget, p._rewind_stale = 0, True
        with mock.patch.object(PlayerService, "_on_radio_fifo", return_value=False):
            p.apply_rewind({"path": self.url})
        self.mpv.loadfile(self.url)
        seen: list[str] = []
        end = time.monotonic() + CHANGE_S + 10
        while time.monotonic() < end and len(seen) < 2:
            title = self.mpv.track_info().get("title") or ""
            if title.startswith("Artist") and title not in seen:
                seen.append(title)
            time.sleep(0.2)
        self.assertEqual(seen, ["Artist - First", "Artist - Second"], json.dumps(self.mpv.status(), default=str))


if __name__ == "__main__":
    unittest.main()
