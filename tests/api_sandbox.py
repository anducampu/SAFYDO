"""The whole backend (backend/main.py), safe to run on a developer's PC.

A copy of the project with every fixed path (/opt, /var/lib, /run, /media)
moved into a temporary folder, and a guard inside Python that refuses to start
programs, to reach the network or D-Bus, to open devices, and to write anywhere
else. Instead of a program `answer` runs (/bin/false: it failed, /bin/true: it
worked and said nothing), and what was asked for is noted in `Sandbox.commands`.
Playback is a real mpv without sound.
"""

from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
MOVED = {
    "/opt/rpi-audio-player": "opt", "/var/lib/audio-player": "state",
    "/run/audio-player": "run", "/media/usb": "usb", "/mnt/": "mnt/",
    "/etc/nginx": "nginx",
}
HARMLESS_DEV = ("/dev/null", "/dev/urandom", "/dev/zero")


class Sandbox:
    def __init__(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="safydo-api-"))
        self.commands: list[list[str]] = []
        self.answer = "/bin/false"
        self.mpv: subprocess.Popen | None = None
        for name in ("opt", "state", "run", "usb/Album one", "mnt", "nginx/sites-enabled"):
            (self.root / name).mkdir(parents=True)
        for part in ("backend", "scripts", "config", "VERSION"):
            source, target = REPO / part, self.root / "opt" / part
            if source.is_dir():
                shutil.copytree(source, target, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy(source, target)
        for path in (self.root / "opt").rglob("*"):
            if path.suffix in (".py", ".yaml"):
                text = path.read_text()
                for old, new in MOVED.items():
                    text = text.replace(old, f"{self.root}/{new}")
                path.write_text(text)
        player = self.root / "opt" / "config" / "player.yaml"
        player.write_text(player.read_text().replace('primary_mac: ""', 'primary_mac: "02:00:00:00:00:01"', 1))
        for i in range(3):
            self.tone(self.root / "usb" / "Album one" / f"0{i + 1} Song.wav")

    @staticmethod
    def tone(path: Path, seconds: int = 30) -> None:
        with wave.open(str(path), "wb") as out:
            out.setnchannels(2)
            out.setsampwidth(2)
            out.setframerate(8000)
            out.writeframes(b"\x00\x04\x00\x04" * 8000 * seconds)

    def start_mpv(self) -> bool:
        exe = shutil.which("mpv")
        if not exe:
            return False
        sock = self.root / "run" / "mpv.sock"
        self.mpv = subprocess.Popen(
            [exe, "--no-config", "--idle=yes", "--keep-open=yes", "--no-video", "--ao=null", "--ytdl=no",
             f"--input-ipc-server={sock}", "--really-quiet"], stdin=subprocess.DEVNULL)
        end = time.monotonic() + 10
        while time.monotonic() < end and not sock.exists():
            time.sleep(0.05)
        return sock.exists()

    def arm(self) -> None:
        """From here on this process can't touch the machine. Never undone: an
        audit hook can't be removed, so the tests run in a process of their own."""
        root = str(self.root)

        def asked(argv) -> None:
            if not isinstance(argv, (list, tuple)):
                argv = [argv]
            self.commands.append([os.fsdecode(a) for a in argv])

        box, real = self, subprocess.Popen

        class Popen(real):  # subclassed: asyncio and type hints use it as a class
            def __init__(self, args, *rest, **kw) -> None:
                asked(args)
                kw.pop("shell", None)
                kw.pop("executable", None)
                super().__init__([box.answer], *rest, **kw)

        subprocess.Popen = Popen

        def hook(event: str, args: tuple) -> None:
            if event == "subprocess.Popen":
                if args[0] not in ("/bin/false", "/bin/true"):
                    raise FileNotFoundError(2, "No such file or directory", str(args[0]))
            elif event in ("os.system", "os.exec", "os.posix_spawn", "os.spawn"):
                asked(args[0])
                raise FileNotFoundError(2, "No such file or directory (sandbox)")
            elif event == "os.kill":
                raise ProcessLookupError(3, "No such process")
            elif event == "socket.connect":
                where = args[1]
                if not (isinstance(where, str) and where.startswith(root)):
                    raise ConnectionRefusedError(111, "Connection refused")
            elif event == "socket.getaddrinfo":
                raise socket.gaierror(-2, "Name or service not known")
            elif event == "open" and isinstance(args[0], (str, bytes, os.PathLike)):
                path = os.path.abspath(os.fsdecode(args[0]))
                flags = args[2] if isinstance(args[2], int) else 0
                if path.startswith("/dev/") and path not in HARMLESS_DEV:
                    raise FileNotFoundError(2, "No such file or directory", path)
                writes = flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT)
                if writes and not path.startswith((root, "/dev/", "/proc/self")):
                    raise PermissionError(13, "Permission denied (sandbox)", path)
            elif event in ("os.remove", "os.rename", "os.rmdir", "os.mkdir", "os.chmod", "os.chown", "os.truncate",
                           "os.symlink", "os.link", "shutil.rmtree"):
                # A symlink's first argument is only what it points to.
                paths = args[1:2] if event in ("os.symlink", "os.link") else args[:2] if event == "os.rename" else args[:1]
                for p in paths:
                    if isinstance(p, (str, bytes, os.PathLike)) and os.path.isabs(os.fsdecode(p)) \
                            and not os.path.abspath(os.fsdecode(p)).startswith(root):
                        raise PermissionError(13, "Permission denied (sandbox)", os.fsdecode(p))

        sys.dont_write_bytecode = True
        sys.addaudithook(hook)

    def close(self) -> None:
        if self.mpv is not None:
            self.mpv.stdin and self.mpv.stdin.close()
