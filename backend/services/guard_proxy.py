"""A proxy on 127.0.0.1 that lets ffmpeg reach only allowed addresses.

ffmpeg follows redirects, playlists, segments and keys by itself, so checking the
first address is not enough. Here every connection it makes is resolved and checked
with station_lookup's rules, and made to the very address that was checked.

ffmpeg can't go around it, whatever a playlist tells it to open: it runs in a
network of its own that holds nothing but this proxy.
"""

from __future__ import annotations

import ctypes
import select
import socket
import socketserver
import subprocess
import threading
import urllib.parse
from typing import Callable

from backend.services import station_lookup as lookup

HEAD_MAX = 64 * 1024
IDLE_S = 60.0
CLONE_NEWNET = 0x40000000


def own_network() -> None:
    """Moves the calling thread (and what it starts) into an empty network."""
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.unshare(CLONE_NEWNET):
        raise OSError(ctypes.get_errno(), "could not isolate the recording's network")
    subprocess.run(["ip", "link", "set", "lo", "up"], check=True, capture_output=True, timeout=10)


def start_behind_proxy(public_only: bool, start: Callable[[str], None]) -> GuardProxy:
    """start(proxy address) runs where only the proxy can be reached."""
    made: list[GuardProxy] = []
    failed: list[BaseException] = []

    def inside() -> None:
        try:
            own_network()
            made.append(GuardProxy(public_only))  # its socket belongs to that network
            start(made[0].url)
        except BaseException as exc:  # noqa: BLE001 - raised below
            failed.append(exc)

    t = threading.Thread(target=inside, name="guard-start")
    t.start()
    t.join()
    if failed:
        if made:
            made[0].server_close()
        raise failed[0]
    # From here, not from inside: its threads connect out through the box's network.
    made[0].serve()
    return made[0]


def _connect(host: str, port: int, proxy: GuardProxy) -> socket.socket | None:
    infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    if not proxy.allows([i[4][0] for i in infos]):
        return None
    last: OSError | None = None
    for info in infos:
        try:
            return socket.create_connection(info[4][:2], timeout=lookup.TIMEOUT)
        except OSError as exc:
            last = exc
    raise last or OSError("no address")


class _Handler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(IDLE_S)
        try:
            self._serve()
        except (OSError, ValueError):
            pass  # either side went away; ffmpeg sees the connection close

    def _refuse(self, status: str) -> None:
        self.request.sendall(f"HTTP/1.1 {status}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode())

    def _serve(self) -> None:
        head = b""
        while b"\r\n\r\n" not in head:
            part = self.request.recv(8192)
            if not part or len(head) > HEAD_MAX:
                return
            head += part
        head, _, rest = head.partition(b"\r\n\r\n")
        lines = head.decode("latin-1").split("\r\n")
        method, target, _version = lines[0].split(" ", 2)
        tunnel = method == "CONNECT"
        parts = urllib.parse.urlsplit("//" + target if tunnel else target)
        if not parts.hostname or not (tunnel or parts.scheme == "http"):
            self._refuse("400 Bad Request")
            return
        try:
            up = _connect(parts.hostname, parts.port or (443 if tunnel else 80), self.server)
        except (OSError, UnicodeError):
            self._refuse("502 Bad Gateway")
            return
        if up is None:
            print(f"recording: refused a connection to {parts.hostname}", flush=True)
            self._refuse("403 Forbidden")
            return
        with up:
            if tunnel:
                self.request.sendall(b"HTTP/1.1 200 OK\r\n\r\n")
                if rest:
                    up.sendall(rest)
            else:
                path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
                # One request per connection: the next one is checked again.
                keep = [x for x in lines[1:] if x.split(":", 1)[0].strip().lower() not in
                        ("connection", "proxy-connection", "proxy-authorization")]
                up.sendall("\r\n".join([f"{method} {path} HTTP/1.1", *keep, "Connection: close", "", ""]).encode("latin-1") + rest)
            self._pump(up, both=tunnel)

    def _pump(self, up: socket.socket, both: bool) -> None:
        ends = {self.request: up, up: self.request}
        while True:
            ready, _, _ = select.select(list(ends), [], [], IDLE_S)
            if not ready:
                return
            for s in ready:
                data = s.recv(65536)
                if not data:
                    return
                if s is up or both:
                    ends[s].sendall(data)


class GuardProxy(socketserver.ThreadingTCPServer):
    daemon_threads = True
    block_on_close = False

    def __init__(self, public_only: bool) -> None:
        super().__init__(("127.0.0.1", 0), _Handler)
        self.public_only = public_only
        self._lock = threading.Lock()

    def allows(self, addresses: list[str]) -> bool:
        """Once anything outside the LAN was asked for, the LAN is closed for good:
        what comes from there may not point back in."""
        with self._lock:
            if not addresses or not all(lookup.address_allowed(a, self.public_only) for a in addresses):
                return False
            if any(lookup.address_allowed(a, True) for a in addresses):
                self.public_only = True
            return True

    def serve(self) -> None:
        threading.Thread(target=self.serve_forever, name="guard-proxy", daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def close(self) -> None:
        self.shutdown()
        self.server_close()
