"""The service that sends the stream out (audio-player-restream.service).

restream.py writes what plays into source.json; config.json holds the settings. Two ways:

* Encoding: one decoder per source feeds a mixer that keeps its own clock and
  fills every gap with silence, and one encoder runs all the time. Listeners stay
  connected through every change of station.
* Original (Auto): the source's own packets, not decoded. A source in another
  codec is another stream: listeners are let go and connect again at the same
  address. What has no original (FM, a live input, a WAV file) is encoded.

Hub hands the result to everyone who listens: players on the network (Server) or
an Icecast server (Icecast). Each of them starts with the Ogg headers.
"""

from __future__ import annotations

import base64
import errno
import json
import os
import re
import signal
import socket
import ssl
import subprocess
import sys
import threading
import time
import urllib.parse
from collections import deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from backend.services import guard_proxy
from backend.services import station_lookup as lookup
from backend.services.restream import COPIED, FORMATS, RUN, bitrate_for, fdk

RATE, FRAME = 48000, 4
TICK_S = 0.1
TICK_BYTES = int(RATE * TICK_S) * FRAME
SECOND = RATE * FRAME
LIVE_MAX_S, FILE_MAX_S = 30, 3  # decoded audio held at most
MAX_LISTENERS = 20
BURST_S = 3.0  # a new listener gets this much at once and starts right away
BEHIND_BYTES = 4 * 1024 * 1024  # a listener this far behind is let go
IDLE_S = 5.0
BACKOFF_S = (1, 2, 5, 10, 20, 30)
META_INT = 16000
SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "fdk_aac_pipe.py"
CODEC_FIFO = RUN.parent / "codec_restream.fifo"
OGG = {"opus", "vorbis", "flac"}


def content_type(codec: str) -> str:
    return "audio/ogg" if codec in OGG else "audio/mpeg" if codec == "mp3" else "audio/aac"


def muxer(codec: str) -> list[str]:
    if codec in OGG:
        return ["-page_duration", "200000", "-f", "ogg"]
    return ["-write_xing", "0", "-id3v2_version", "0", "-f", "mp3"] if codec == "mp3" else ["-f", "adts"]


def encoder_cmd(fmt: str, kbps: int) -> list[str]:
    kbps, lib = bitrate_for(fmt, kbps), fdk()
    if fmt in ("aac", "he-aac", "he-aac-v2") and lib:
        return ["/usr/bin/python3", "-I", str(SCRIPT), lib, fmt, str(kbps)]
    codec = {"mp3": ["libmp3lame"], "opus": ["libopus"], "vorbis": ["libvorbis"], "aac": ["aac"],
             "flac": ["flac", "-compression_level", "5"]}[fmt]
    rate = [] if fmt == "flac" else ["-b:a", f"{kbps}k"]
    return ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-f", "s16le", "-ar", str(RATE), "-ac", "2",
            "-probesize", "32", "-i", "pipe:0", "-c:a", *codec, *rate, "-flush_packets", "1", *muxer(fmt), "pipe:1"]


def input_args(src: dict) -> list[str]:
    kind = src["kind"]
    seek = ["-ss", str(src["start"])] if not src["live"] and src["start"] > 0 else []
    if kind == "fm":
        return ["-f", "alsa", "-sample_rate", "48000", "-channels", "2",
                "-c:a", "pcm_s16le" if src["sample"] == "s16le" else "pcm_s32le", "-i", src["pcm"]]
    if kind == "input":
        try:
            rate = int((RUN.parent / "codec_rate").read_text())
        except (OSError, ValueError):
            rate = 48000
        return ["-f", "s16le", "-ar", str(rate), "-ac", "2", "-probesize", "32", "-i", str(CODEC_FIFO)]
    if kind == "file":
        return ["-protocol_whitelist", "file", *seek, "-i", f"file:{src['path']}"]
    out = ["-user_agent", src["agent"], "-rw_timeout", "20000000", "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto",
           "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "15"]
    if src["headers"]:
        out += ["-headers", "".join(f"{h}\r\n" for h in src["headers"])]
    return [*out, *seek, "-i", src["url"]]


class Hub:
    """The stream as it is now, and everyone who listens to it."""

    def __init__(self) -> None:
        self.cond = threading.Condition()
        self.codec = ""  # "" = nothing yet
        self.gen = 0  # rises when listeners have to start over
        self.title = ""
        self._ogg = False
        self._page = b""
        self._head: list[bytes] = []
        self._head_open = False
        self._recent: deque[tuple[float, bytes]] = deque()
        self._subs: set[Listener] = set()
        self.wrote_at = 0.0
        self.key: tuple = ()

    def begin(self, codec: str, key: tuple) -> None:
        """Another stream comes. The same kind goes on for whoever listens."""
        with self.cond:
            if self.codec and key == self.key:
                self._page = b""
                return
            self.codec, self.key, self._ogg = codec, key, codec in OGG
            self.gen += 1
            self._page, self._head, self._head_open = b"", [], False
            self._recent.clear()
            for s in self._subs:
                s.over = True
            self._subs.clear()
            self.cond.notify_all()

    def hold(self) -> None:
        """What was sent so far is over: who comes now waits for what is next."""
        with self.cond:
            self.wrote_at = 0.0
            self._recent.clear()

    def write(self, data: bytes) -> None:
        with self.cond:
            chunks = self._pages(data) if self._ogg else [data]
            now = time.monotonic()
            for c in chunks:
                self._recent.append((now, c))
                for s in list(self._subs):
                    s.queue.append(c)
                    s.size += len(c)
                    if s.size > BEHIND_BYTES:
                        s.over = True
                        self._subs.discard(s)
            while self._recent and now - self._recent[0][0] > BURST_S:
                self._recent.popleft()
            if chunks:
                self.wrote_at = now
                self.cond.notify_all()

    def _pages(self, data: bytes) -> list[bytes]:
        """Whole Ogg pages, so that nobody starts in the middle of one. The
        headers (everything before the first page with audio) are kept aside."""
        self._page += data
        out = []
        while True:
            at = self._page.find(b"OggS")
            if at < 0:
                self._page = self._page[-3:]
                break
            page = self._page = self._page[at:]
            if len(page) < 27 or len(page) < 27 + page[26]:
                break
            size = 27 + page[26] + sum(page[27:27 + page[26]])
            if len(page) < size:
                break
            page, self._page = page[:size], page[size:]
            if page[5] & 2:  # the first page of a stream, also of one that follows another
                self._head, self._head_open = [], True
                self._recent.clear()
            elif self._head_open and page[6:14] not in (b"\0" * 8, b"\xff" * 8):
                self._head_open = False
            if self._head_open:
                self._head.append(page)
                for s in self._subs:
                    s.queue.append(page)
                    s.size += len(page)
            else:
                out.append(page)
        return out

    def join(self) -> Listener:
        with self.cond:
            s = Listener(self)
            s.queue.extend(self._head)
            if not self._head_open:
                s.queue.extend(c for _t, c in self._recent)
            s.size = sum(map(len, s.queue))
            self._subs.add(s)
            return s

    def leave(self, s: Listener) -> None:
        with self.cond:
            self._subs.discard(s)

    @property
    def flowing(self) -> bool:
        return time.monotonic() - self.wrote_at < IDLE_S


class Listener:
    def __init__(self, hub: Hub) -> None:
        self.hub, self.codec = hub, hub.codec
        self.queue: deque[bytes] = deque()
        self.size, self.over = 0, False

    def get(self, timeout: float) -> bytes | None:
        """The next piece; b"" when nothing came in time; None when it is over."""
        with self.hub.cond:
            if not self.queue and not self.over:
                self.hub.cond.wait(timeout)
            if self.over:
                return None
            data = b"".join(self.queue)
            self.queue.clear()
            self.size = 0
            return data


class Job:
    """One ffmpeg. A station's or a link's runs where only the checking proxy can be reached."""

    def __init__(self, src: dict, args: list[str]) -> None:
        self.proxy: guard_proxy.GuardProxy | None = None
        self.proc: subprocess.Popen | None = None
        self.errors: deque[str] = deque(maxlen=5)
        cmd = ["ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin"]

        def begin(via: str = "") -> None:
            self.proc = subprocess.Popen([*cmd, *(["-http_proxy", via] if via else []), *args], stdin=subprocess.DEVNULL,
                                         stdout=subprocess.PIPE, stderr=subprocess.PIPE, bufsize=0)

        if src["kind"] == "url":
            self.proxy = guard_proxy.start_behind_proxy(src["public"], begin)
        else:
            begin()
        threading.Thread(target=self._listen, name="errors", daemon=True).start()

    def _listen(self) -> None:
        with self.proc.stderr as lines:
            for line in lines:
                self.errors.append(line.decode("utf-8", "replace").strip())

    def why(self) -> str:
        text = re.sub(r"https?://\S+", "the stream", self.errors[-1]) if self.errors else "nothing arrived"
        return re.sub(r"^\[[^]]*\]\s*", "", text)[:200]

    def close(self) -> None:
        if self.proc and self.proc.poll() is None:
            self.proc.kill()
        if self.proc:
            self.proc.wait()
        proxy, self.proxy = self.proxy, None
        if proxy:
            proxy.close()

    def finish(self) -> None:
        """By whoever reads it, at the end."""
        self.close()
        self.proc.stdout.close()


class Decoder:
    """A source as 48 kHz PCM, started again when a live one drops."""

    def __init__(self, src: dict) -> None:
        self.src, self.live = src, src["live"]
        self.cond = threading.Condition()
        self.chunks: deque[bytes] = deque()
        self.size, self.ended, self.closed, self.filling = 0, False, False, True
        self.error = ""
        self.job: Job | None = None
        threading.Thread(target=self._run, name="decoder", daemon=True).start()

    def _run(self) -> None:
        tries = 0
        while not self.closed:
            got = False
            try:
                filters = ",".join([*self.src["filters"], f"aresample={RATE}"])
                job = Job(self.src, [*input_args(self.src), "-vn", "-map", "0:a:0", "-af", filters, "-ac", "2", "-ar", str(RATE),
                                     "-f", "s16le", "pipe:1"])
                self.job = job
                if self.closed:
                    job.finish()
                    break
                while data := job.proc.stdout.read(65536):
                    got = True
                    self.error = ""
                    self._put(data)
                job.proc.wait()
                if not got:
                    time.sleep(0.1)
                    self.error = job.why()
                job.finish()
            except Exception as exc:  # noqa: BLE001 - shown, and tried again
                self.error = str(exc)[:200]
            if got and not self.live:
                break
            tries = 0 if got else tries + 1
            if not self.live and tries > 3:
                break
            for _ in range(BACKOFF_S[min(tries, len(BACKOFF_S) - 1)] * 5):
                if self.closed:
                    break
                time.sleep(0.2)
        with self.cond:
            self.ended = True

    def _put(self, data: bytes) -> None:
        with self.cond:
            self.chunks.append(data)
            self.size += len(data)
            if self.live:
                if self.size > LIVE_MAX_S * SECOND:
                    self._trim(5 * SECOND)
            else:
                while self.size > FILE_MAX_S * SECOND and not self.closed:
                    self.cond.wait(1)

    def _trim(self, keep: int) -> None:
        data = b"".join(self.chunks)
        cut = max(0, len(data) - keep)
        data = data[cut - cut % FRAME:]
        self.chunks = deque([data])
        self.size = len(data)

    def take(self, want: int) -> bytes:
        with self.cond:
            if self.filling:
                if self.size < SECOND and not self.ended:
                    return b""
                self.filling = False
            out = bytearray()
            while self.chunks and len(out) < want:
                c = self.chunks.popleft()
                room = want - len(out)
                out += c[:room]
                if len(c) > room:
                    self.chunks.appendleft(c[room:])
            self.size -= len(out)
            if len(out) < want and not self.ended:
                self.filling = True  # ran dry: gather a second first
            self.cond.notify_all()
            return bytes(out)

    @property
    def done(self) -> bool:
        return self.ended and self.size < FRAME

    def close(self) -> None:
        with self.cond:
            self.closed = True
            self.cond.notify_all()
        if self.job:
            self.job.close()


class Mixer:
    """Silence or the source, in step with the clock, into one encoder."""

    def __init__(self, hub: Hub, fmt: str, kbps: int) -> None:
        self.hub, self.fmt, self.kbps = hub, fmt, kbps
        self.lock = threading.Lock()
        self.now: Decoder | None = None
        self.next: Decoder | None = None
        self.paused = False
        self.closed = False
        self.error = ""
        self.proc: subprocess.Popen | None = None
        self.thread = threading.Thread(target=self._run, name="mixer", daemon=True)
        self.thread.start()

    def play(self, src: dict | None) -> None:
        with self.lock:
            old = [self.next]
            if src is None or not src.get("follows") or not self.now or not self.now.ended:
                old.append(self.now)
                self.now = None
            self.next = Decoder(src) if src else None
        for d in old:
            if d:
                d.close()

    def _piece(self) -> bytes:
        with self.lock:
            if self.now and self.now.done and self.next:
                self.now = None
            if not self.now and self.next:
                self.now, self.next = self.next, None
            if self.paused or not self.now:
                return b""
            data = self.now.take(TICK_BYTES)
            return data[:len(data) - len(data) % FRAME]

    def _start(self) -> None:
        self.hub.begin(self.fmt, ("encoded", self.fmt, self.kbps))
        self.proc = subprocess.Popen(encoder_cmd(self.fmt, self.kbps), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)
        proc = self.proc

        def pump() -> None:
            with proc.stdout as out:
                while data := out.read(16384):
                    if not self.closed:
                        self.hub.write(data)

        def errors() -> None:
            with proc.stderr as lines:
                for line in lines:
                    self.error = line.decode("utf-8", "replace").strip()[:200]

        threading.Thread(target=pump, name="encoded", daemon=True).start()
        threading.Thread(target=errors, name="errors", daemon=True).start()

    def _run(self) -> None:
        silence = bytes(TICK_BYTES)
        due = time.monotonic()
        while not self.closed:
            try:
                if self.proc is None or self.proc.poll() is not None:
                    if self.proc is not None:
                        time.sleep(2)
                    if self.closed:
                        break
                    self._start()
                    due = time.monotonic()
                data = self._piece()
                self.proc.stdin.write(data + silence[len(data):])
            except OSError:
                continue  # the encoder ended: started again
            due += TICK_S
            wait = due - time.monotonic()
            if wait > 0:
                time.sleep(wait)
            elif wait < -5:
                due = time.monotonic()  # the box was held up: no race to catch up
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc.stdin.close()

    def close(self) -> None:
        self.closed = True
        self.play(None)
        self.thread.join(5)


class Copier:
    """The source's own packets, in the container its codec travels in."""

    def __init__(self, hub: Hub, src: dict) -> None:
        self.hub, self.src, self.closed, self.failed, self.error = hub, src, False, False, ""
        self.job: Job | None = None
        self.thread = threading.Thread(target=self._run, name="copier", daemon=True)
        self.thread.start()

    def _run(self) -> None:
        src, tries, ever = self.src, 0, False
        pace = [] if src["live"] else ["-re"]
        while not self.closed:
            got = False
            try:
                job = self.job = Job(src, [*pace, *input_args(src), "-vn", "-map", "0:a:0", "-map_metadata", "-1", "-c:a", "copy",
                                           "-flush_packets", "1", *muxer(src["codec"]), "pipe:1"])
                while not self.closed and (data := job.proc.stdout.read(16384)):
                    if not got:
                        got, ever, self.error = True, True, ""
                        self.hub.begin(src["codec"], ("copy", src["codec"], src["rate"], src["channels"]))
                    self.hub.write(data)
                if not got and not self.closed:
                    time.sleep(0.1)
                    self.error = job.why()
                job.finish()
            except Exception as exc:  # noqa: BLE001 - shown, and tried again
                self.error = str(exc)[:200]
            if got and not src["live"]:
                return
            tries = 0 if got else tries + 1
            if tries >= 3 and not ever:  # one that worked is a station out of reach: it comes back
                self.failed = True  # encoded instead
                return
            for _ in range(BACKOFF_S[min(tries, len(BACKOFF_S) - 1)] * 5):
                if self.closed:
                    return
                time.sleep(0.2)

    def close(self) -> None:
        self.closed = True
        if self.job:
            self.job.close()
        self.thread.join(5)


class Server(ThreadingHTTPServer):
    """Players on the network connect here, without an Icecast."""

    daemon_threads = True
    allow_reuse_address = True
    address_family = socket.AF_INET6

    def __init__(self, hub: Hub, cfg: dict) -> None:
        self.hub, self.cfg = hub, cfg
        self.count, self.open, self.lock = 0, 0, threading.Lock()
        super().__init__(("::", cfg["port"]), _Player)
        threading.Thread(target=self.serve_forever, name="server", daemon=True).start()

    def server_bind(self) -> None:
        self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        super().server_bind()

    def process_request(self, request, client_address) -> None:
        with self.lock:
            full = self.open >= MAX_LISTENERS * 2
            self.open += not full
        if full:
            self.shutdown_request(request)
        else:
            super().process_request(request, client_address)

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            with self.lock:
                self.open -= 1

    def handle_error(self, request, client_address) -> None:
        pass  # a player that went away


class _Player(BaseHTTPRequestHandler):
    server: Server
    timeout = 20
    server_version, sys_version = "Safydo", ""

    def log_message(self, *args) -> None:
        pass

    def do_HEAD(self) -> None:
        self._answer(False)

    def do_GET(self) -> None:
        self._answer(True)

    def _answer(self, body: bool) -> None:
        srv, mount = self.server, self.server.cfg["mount"]
        path = urllib.parse.urlsplit(self.path).path
        if path == mount + ".m3u":
            host = self.headers.get("Host", "")
            text = f"http://{host}{mount}\n".encode() if re.fullmatch(r"[A-Za-z0-9.:\[\]-]{1,260}", host) else b""
            self.send_response(200)
            self.send_header("Content-Type", "audio/x-mpegurl")
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text if body else b"")
            return
        if path != mount:
            self.send_error(404)
            return
        until = time.monotonic() + 8
        while body and not (srv.hub.codec and srv.hub.flowing) and time.monotonic() < until:
            time.sleep(0.2)  # between two stations: hold on instead of refusing
        if not srv.hub.codec or (body and not srv.hub.flowing):
            self.send_error(503, "Nothing is playing")
            return
        with srv.lock:
            if body and srv.count >= MAX_LISTENERS:
                body = None
            elif body:
                srv.count += 1
        if body is None:
            self.send_error(503, "Too many listeners")
            return
        sub = srv.hub.join() if body else None
        try:
            codec = sub.codec if sub else srv.hub.codec
            titles = self.headers.get("Icy-MetaData") == "1" and codec not in OGG
            self.send_response(200)
            self.send_header("Content-Type", content_type(codec))
            self.send_header("Cache-Control", "no-cache, no-store")
            self.send_header("icy-name", srv.cfg["name"].encode("ascii", "replace").decode())
            if titles:
                self.send_header("icy-metaint", str(META_INT))
            self.end_headers()
            if sub:
                self._stream(sub, titles)
        finally:
            if sub:
                srv.hub.leave(sub)
                with srv.lock:
                    srv.count -= 1

    def _stream(self, sub: Listener, titles: bool) -> None:
        left, told, idle = META_INT, None, time.monotonic()
        while (data := sub.get(5)) is not None:
            if not data:
                if time.monotonic() - idle > 60:
                    return
                continue
            idle = time.monotonic()
            if not titles:
                self.wfile.write(data)
                continue
            out = bytearray()
            while data:
                part, data = data[:left], data[left:]
                out += part
                left -= len(part)
                if not left:
                    title = self.server.hub.title
                    out += icy_block(title) if title != told else b"\0"
                    told, left = title, META_INT
            self.wfile.write(out)


def icy_block(title: str) -> bytes:
    text = f"StreamTitle='{title.replace(chr(39), chr(8217))}';".encode()[:255 * 16]
    n = (len(text) + 15) // 16
    return bytes([n]) + text.ljust(n * 16, b"\0")


class Icecast:
    """Sends the stream to an Icecast server and connects again when it has to."""

    def __init__(self, hub: Hub, cfg: dict) -> None:
        self.hub, self.cfg = hub, cfg
        self.connected, self.error, self.count = False, "", None
        self._told: tuple = ()
        self._agent = "User-Agent: Safydo"
        login = f"{cfg['username']}:{cfg['password']}".encode()
        self._auth = "Authorization: Basic " + base64.b64encode(login).decode()
        self._old = False  # an Icecast before 2.4 only knows SOURCE
        threading.Thread(target=self._run, name="icecast", daemon=True).start()
        threading.Thread(target=self._aside, name="icecast-info", daemon=True).start()

    def _connect(self) -> socket.socket:
        host, port, last = self.cfg["host"], self.cfg["host_port"], None
        for info in socket.getaddrinfo(host, port, type=socket.SOCK_STREAM):
            # This box's own services answer there; its Icecast has its own setting.
            if self.cfg["server"] == "external" and (info[4][0].split("%")[0] in ("127.0.0.1", "::1") or lookup._is_own_address(info[4][0])):
                raise OSError("that is this box: choose the Icecast on this box instead")
            try:
                s = socket.create_connection(info[4][:2], timeout=10)
                break
            except OSError as exc:
                last = exc
        else:
            raise last or OSError("no address")
        if self.cfg["tls"] != "none":
            ctx = ssl.create_default_context()
            if self.cfg["tls"] == "noverify":
                ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            s = ctx.wrap_socket(s, server_hostname=host)
        return s

    @staticmethod
    def _head(s: socket.socket) -> str:
        head = b""
        while b"\r\n\r\n" not in head and len(head) < 16384:
            part = s.recv(1024)
            if not part:
                break
            head += part
        return head.decode("latin-1")

    def _ask(self, method: str, path: str, *headers: str) -> socket.socket:
        s = self._connect()
        host = self.cfg["host"]
        lines = [f"{method} {path} HTTP/1.{0 if method == 'SOURCE' else 1}",
                 f"Host: {f'[{host}]' if ':' in host else host}:{self.cfg['host_port']}", self._agent, *headers, "", ""]
        s.sendall("\r\n".join(lines).encode("utf-8"))
        return s

    def _open(self, codec: str) -> socket.socket:
        about = [self._auth, f"Content-Type: {content_type(codec)}", f"Ice-Name: {self.cfg['name']}",
                 f"Ice-Public: {int(self.cfg['public'])}"]
        for old in ((True,) if self._old else (False, True)):
            s = self._ask("SOURCE" if old else "PUT", self.cfg["mount"], *about, *([] if old else ["Expect: 100-continue"]))
            m = re.match(r"\S+ (\d{3})", self._head(s))
            code = int(m[1]) if m else 0
            if code in (100, 200):
                self._old = old
                s.settimeout(15)
                return s
            s.close()
            if code == 401:
                raise OSError("the server refuses the username or password")
            if code == 403:
                raise OSError("the server refuses: the address is in use, or not allowed")
            if old:
                raise OSError(f"the server refuses ({code or 'no answer'})")
        raise OSError("the server refuses")

    def _run(self) -> None:
        tries = 0
        while True:
            sub = self.hub.join()
            if not self.hub.codec or not self.hub.flowing:
                self.hub.leave(sub)
                time.sleep(0.3)  # nothing to send yet: a silent source would be dropped
                continue
            good = 0.0
            try:
                with self._open(sub.codec) as s:
                    self.connected, self.error, self._told, good = True, "", (), time.monotonic()
                    idle = good
                    while (data := sub.get(2)) is not None:
                        if data:
                            s.sendall(data)
                            idle = time.monotonic()
                        elif time.monotonic() - idle > 8:
                            break  # paused: the server would drop us anyway
            except (OSError, ValueError) as exc:
                self.error = str(exc.strerror if isinstance(exc, socket.gaierror) else exc)[:200] or type(exc).__name__
            self.connected = False
            self.hub.leave(sub)
            if good and (sub.over or time.monotonic() - good > 30):
                tries = 0
            else:
                tries += 1
            time.sleep(0.5 if not tries else BACKOFF_S[min(tries, len(BACKOFF_S)) - 1])

    def _aside(self) -> None:
        """The title (Ogg streams can't take one from outside) and how many listen."""
        n = 0
        while True:
            time.sleep(2)
            if not self.connected:
                self.count = None
                continue
            n += 1
            try:
                now = (self.hub.gen, self.hub.title)
                if self.hub.codec not in OGG and now != self._told:
                    q = urllib.parse.urlencode({"mode": "updinfo", "mount": self.cfg["mount"], "charset": "UTF-8", "song": now[1]})
                    with self._ask("GET", f"/admin/metadata?{q}", self._auth, "Connection: close") as s:
                        self._head(s)
                    self._told = now
                if n % 5 == 1:
                    self.count = self._listeners()
            except (OSError, ValueError, LookupError, TypeError, AttributeError):
                pass  # not every server tells

    def _listeners(self) -> int | None:
        with self._ask("GET", "/status-json.xsl", "Connection: close") as s:
            body = b""
            while len(body) < 512 * 1024 and (part := s.recv(65536)):
                body += part
        stats = json.loads(body.split(b"\r\n\r\n", 1)[1])["icestats"].get("source") or []
        for one in stats if isinstance(stats, list) else [stats]:
            if urllib.parse.urlsplit(str(one.get("listenurl"))).path == self.cfg["mount"]:
                return int(one["listeners"])
        return None


class Engine:
    def __init__(self, cfg: dict) -> None:
        self.cfg, self.hub = cfg, Hub()
        self.auto = cfg["format"] == "auto"
        self.fmt = cfg["encode_format"] if self.auto else cfg["format"]
        self.mixer: Mixer | None = None
        self.copier: Copier | None = None
        self.src: dict | None = None
        self.begun = False
        self.bad_seq = 0  # a source whose original could not be sent on
        self.out = Server(self.hub, cfg) if cfg["server"] == "direct" else Icecast(self.hub, cfg)

    def first(self, src: dict | None) -> dict | None:
        """Started again in the middle of a file (a setting changed, or a crash):
        from where the player is now, not from where it was when it was told."""
        if not self.begun and src and not src["live"] and not src["paused"]:
            now = time.monotonic()  # one clock for the whole box
            src = {**src, "start": src["start"] + max(0.0, now - src.get("at", now))}
        self.begun = True
        return src

    def follow(self, src: dict | None) -> None:
        if src and src["kind"] == "none":
            src = None
        if self.auto and src and not src["codec"] and src["kind"] in ("file", "url"):
            return  # mpv is still opening it; the source before it stays the one to compare with
        old, self.src = self.src, src
        self.hub.title = src["title"] if src else ""
        if not self.auto:
            self._encode(src, old)
            return
        paused = bool(src and src["paused"])
        copy = bool(src and src["codec"] in COPIED and src["kind"] in ("file", "url") and src["seq"] != self.bad_seq)
        if self.copier and self.copier.failed and src and self.copier.src["seq"] == src["seq"]:
            print(f"restream: the original can't be sent on ({self.copier.error}): encoding", flush=True)
            self.bad_seq, copy = src["seq"], False
        keep = copy and not paused and self.copier and self.copier.src["seq"] == src["seq"]
        if self.copier and not keep:
            self.copier.close()
            self.copier = None
            self.hub.hold()
        if copy or not src:
            if self.mixer:
                self.mixer.close()
                self.mixer = None
                self.hub.hold()
            if copy and not paused and not self.copier:
                self.copier = Copier(self.hub, src)
        else:
            self._encode(src, old)

    def _encode(self, src: dict | None, old: dict | None) -> None:
        fresh = self.mixer is None
        if fresh:
            self.mixer = Mixer(self.hub, self.fmt, self.cfg["bitrate"])
        paused = bool(src and src["paused"])
        # A paused file isn't fetched; it starts over from its place (a new seq).
        if fresh or not old or not src or old["seq"] != src["seq"]:
            self.mixer.play(None if not src or (paused and not src["live"]) else src)
        self.mixer.paused = paused

    def status(self) -> dict:
        out, d = self.out, self.mixer.now if self.mixer else None
        source_error = self.copier.error if self.copier else (d.error if d else "") or (self.mixer.error if self.mixer else "")
        if isinstance(out, Icecast) and not out.connected and self.hub.flowing:
            state = "connecting"
        elif not self.src:
            state = "silence" if self.mixer else "waiting"
        elif self.src["paused"]:
            state = "paused"
        else:
            state = "sending" if self.hub.flowing else "waiting"
        codec = self.hub.codec if self.hub.flowing else ""
        name = FORMATS[codec][0] if codec else ""
        kbps = bitrate_for(self.fmt, self.cfg["bitrate"]) if self.mixer else 0
        return {
            "at": time.time(), "state": state, "listeners": out.count, "original": bool(self.copier),
            "sending": f"{name} {kbps} kbps" if name and kbps else name,
            "error": (out.error if isinstance(out, Icecast) and not out.connected else "") or source_error,
        }

    def run(self) -> None:
        stamp, wrote, said = None, 0.0, {}
        while True:
            try:
                st = os.stat(RUN / "source.json")
                if (st.st_mtime_ns, st.st_ino) != stamp or (self.copier and self.copier.failed):
                    stamp = (st.st_mtime_ns, st.st_ino)
                    src = json.loads((RUN / "source.json").read_text())
                    self.follow(self.first(src))
            except (OSError, ValueError):
                pass
            now = self.status()
            if {**now, "at": 0} != said or time.monotonic() - wrote > 3:
                said, wrote = {**now, "at": 0}, time.monotonic()
                write_status(now)
            time.sleep(0.25)


def write_status(now: dict) -> None:
    tmp = RUN / "status.tmp"
    tmp.write_text(json.dumps(now))
    tmp.replace(RUN / "status.json")


def main() -> int:
    signal.signal(signal.SIGTERM, lambda *_: os._exit(0))  # systemd ends the ffmpegs with us
    cfg = json.loads((RUN / "config.json").read_text())
    try:
        os.mkfifo(CODEC_FIFO, 0o600)
    except FileExistsError:
        pass
    while True:
        try:
            engine = Engine(cfg)
            break
        except OSError as exc:  # said on the page, and tried again
            why = f"Port {cfg['port']} is used by something else" if exc.errno == errno.EADDRINUSE else str(exc)
            write_status({"at": time.time(), "state": "connecting", "listeners": None, "original": False, "sending": "", "error": why})
            time.sleep(4)
    engine.run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
