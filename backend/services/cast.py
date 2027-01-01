"""AirPlay and Spotify Connect: a phone sends its sound to the box.

    shairport-sync / librespot -> FIFO -> mpv -> every output

Each receiver is a program of its own (audio-player-airplay / -spotify), runs as
an unprivileged user, and only while its module is on. It is installed the first
time it is switched on (scripts/cast_setup.sh). Its audio is raw PCM through a
FIFO, like the FM tuners', so volume, equalizer, meters and outputs just work.

The phone's volume works inside the receiver, below the box's own: a phone that
connects can turn itself down, never the room up.

When the phone starts, it takes over what plays. When it ends, the box is silent
as after a Stop, and Play brings back what was on before. When something else is
chosen on the box, the receiver is restarted: that disconnects the phone.
"""

from __future__ import annotations

import base64
import binascii
import os
import pwd
import re
import select
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from backend.services.mpv import MpvError
from backend.services.radio import raw_pcm_options
from backend.textsafe import display

RUN = Path("/run/audio-player/cast")
USER = "safydo-cast"
RATE = 44100
# About a second: librespot writes as fast as it is read, and what is buffered
# is heard after a skip on the phone.
BUFFER = "512K"
PAUSED_MAX_S = 600.0  # a phone that paused and was forgotten
EVENT_MAX = 65536
KINDS: dict[str, dict[str, str]] = {
    "airplay": {"label": "AirPlay", "program": "/usr/bin/shairport-sync"},
    "spotify": {"label": "Spotify", "program": "/usr/local/lib/safydo/librespot"},
}
_ITEM = re.compile(
    rb"<item><type>([0-9a-f]{8})</type><code>([0-9a-f]{8})</code><length>\d+</length>"
    rb"(?:\s{0,8}<data encoding=\"base64\">([A-Za-z0-9+/=\s]*)</data>)?</item>")


def unit(kind: str) -> str:
    return f"audio-player-{kind}.service"


def audio_fifo(kind: str) -> str:
    return str(RUN / f"{kind}.pcm")


def is_cast(path: Any) -> bool:
    return any(path == audio_fifo(k) for k in KINDS)


def airplay_events(buf: bytes) -> tuple[list[tuple[str, str]], bytes]:
    """shairport-sync's metadata pipe -> [(event, text)], what is left of buf."""
    names = {b"pbeg": "begin", b"pend": "end", b"pfls": "paused", b"prsm": "playing",
             b"asar": "artist", b"minm": "title", b"snam": "client"}
    out, end = [], 0
    for m in _ITEM.finditer(buf):
        end = m.end()
        name = names.get(bytes.fromhex(m[2].decode()))
        if name:
            try:
                text = base64.b64decode(m[3] or b"").decode("utf-8", "replace")
            except (binascii.Error, ValueError):
                text = ""
            out.append((name, text))
    return out, buf[end:][-EVENT_MAX:]


def spotify_events(buf: bytes) -> tuple[list[tuple[str, str]], bytes]:
    """scripts/cast_event.sh writes a line per event: event US title US artist."""
    *lines, rest = buf.split(b"\n")
    out = []
    for line in lines:
        event, title, artist, *_ = [*line.decode("utf-8", "replace").split("\x1f"), "", "", ""]
        if event == "track_changed":
            out += [("artist", artist), ("title", title)]
        elif event == "playing":
            out += [("begin", ""), ("playing", "")]
        elif event == "paused":
            out.append(("paused", ""))
        elif event in ("stopped", "session_disconnected"):
            out.append(("end", ""))
    return out, rest[-EVENT_MAX:]


READERS = {"airplay": airplay_events, "spotify": spotify_events}


class Cast:
    def __init__(self, player, install_dir: Path, enabled: Callable[[str], bool],
                 hostname: Callable[[], str] = lambda: socket.gethostname().split(".")[0]) -> None:
        self.player, self.mpv = player, player.mpv
        self.script = install_dir / "scripts" / "cast_setup.sh"
        self.enabled, self.hostname = enabled, hostname
        self._lock = threading.RLock()
        self.active: str | None = None
        self._info: dict[str, dict] = {k: {} for k in KINDS}
        self._paused_at: float | None = None
        self._pipes: dict[str, tuple[int, int]] = {}  # (audio, events), held open
        self._bufs = {k: b"" for k in KINDS}
        self._busy: set[str] = set()
        # One change of a receiver at a time: a switch-off must not overtake the
        # start it follows, or the receiver runs on with its module off.
        self._units = threading.Lock()
        self.errors: dict[str, str] = {}
        self._wake_r, self._wake_w = os.pipe()

    # --- the programs ----------------------------------------------------------

    @staticmethod
    def _run(*args: str, timeout: int = 20) -> subprocess.CompletedProcess | None:
        try:
            return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=timeout, check=False)
        except (OSError, subprocess.SubprocessError):
            return None

    @staticmethod
    def installed(kind: str) -> bool:
        """The program, and the user it runs as: someone may have had the program already."""
        try:
            pwd.getpwnam(USER)
        except KeyError:
            return False
        return os.access(KINDS[kind]["program"], os.X_OK)

    def apply(self) -> None:
        """Bring the receivers in line with their switches, installing one that
        was just switched on. Slow work happens on a thread."""
        with self._units:
            self._apply()

    def _apply(self) -> None:
        for kind in KINDS:
            if not self.enabled(kind):
                with self._lock:
                    if self.active == kind:
                        self._end(kind)
                self._run("systemctl", "stop", unit(kind))
                self.errors.pop(kind, None)
            elif self.installed(kind):
                self._start(kind)
            elif kind not in self._busy:
                self._busy.add(kind)
                threading.Thread(target=self._install, args=(kind,), daemon=True, name=f"cast-{kind}").start()

    def _install(self, kind: str) -> None:
        # In a unit of its own: a restart of the backend must not cut apt off.
        self.errors.pop(kind, None)
        try:
            done = self._run("systemd-run", "--wait", "--collect", "--pipe", "--quiet", f"--unit=audio-player-{kind}-setup",
                             str(self.script), "install", kind, timeout=900)
            if done is None or done.returncode != 0 or not self.installed(kind):
                lines = [x for x in ((done.stderr if done else "") or "").splitlines() if x.strip()]
                self.errors[kind] = display(lines[-1] if lines else "it could not be installed", 200)
        finally:
            self._busy.discard(kind)
        if self.installed(kind):
            with self._units:
                if self.enabled(kind):
                    self._start(kind)

    def _start(self, kind: str) -> None:
        try:
            changed = self._prepare(kind)
        except (OSError, KeyError) as exc:
            self.errors[kind] = display(f"could not start: {exc}", 200)
            return
        self._run("systemctl", "reset-failed", unit(kind))
        done = self._run("systemctl", "restart" if changed else "start", unit(kind))
        if done is None or done.returncode != 0:
            self.errors[kind] = "The receiver did not start"
        else:
            self.errors.pop(kind, None)

    def _prepare(self, kind: str) -> bool:
        """Its pipes and settings. True: the settings are not those it runs with."""
        who = pwd.getpwnam(USER)
        RUN.mkdir(mode=0o755, parents=True, exist_ok=True)  # root's: nothing in it can be swapped
        with self._lock:
            if kind not in self._pipes:
                fds = []
                for path in (audio_fifo(kind), str(RUN / f"{kind}.events")):
                    if not os.path.exists(path):
                        os.mkfifo(path, 0o600)
                    os.chown(path, who.pw_uid, who.pw_gid)
                    # Open both ways for good: the receiver never finds it closed
                    # (it would give up), and mpv never reaches its end.
                    fds.append(os.open(path, os.O_RDWR | os.O_NONBLOCK))
                self._pipes[kind] = (fds[0], fds[1])
                os.write(self._wake_w, b"x")
        name = self.hostname()
        events = RUN / f"{kind}.events"
        text = (
            f'general = {{ name = "{name}"; output_backend = "pipe"; volume_range_db = 40; volume_control_profile = "flat"; }};\n'
            'sessioncontrol = { allow_session_interruption = "yes"; };\n'
            f'metadata = {{ enabled = "yes"; include_cover_art = "no"; pipe_name = "{events}"; }};\n'
            f'pipe = {{ name = "{audio_fifo(kind)}"; }};\n'
        ) if kind == "airplay" else f'LIBRESPOT_NAME="{name}"\n'
        conf = RUN / f"{kind}.conf"
        try:
            if conf.read_text() == text:
                return False
        except OSError:
            pass
        conf.write_text(text)
        return True

    # --- what the receivers say ------------------------------------------------

    def start(self) -> None:
        self.adopt()
        threading.Thread(target=self._listen, daemon=True, name="cast-events").start()
        threading.Thread(target=self.apply, daemon=True, name="cast-apply").start()

    def _listen(self) -> None:
        while True:
            try:
                self._look()
            except Exception as exc:  # noqa: BLE001 - never lose the thread
                print(f"cast: {exc!r}", flush=True)
                time.sleep(1)

    def _look(self) -> None:
        fds = {ev: kind for kind, (_a, ev) in list(self._pipes.items())}
        # Nothing on: sleeps until something is switched on.
        ready, _, _ = select.select([self._wake_r, *fds], [], [], 30.0 if self.active else None)
        for fd in ready:
            if fd == self._wake_r:
                os.read(fd, 64)
                continue
            kind = fds[fd]
            events, self._bufs[kind] = READERS[kind](self._bufs[kind] + os.read(fd, EVENT_MAX))
            for name, text in events:
                self.on_event(kind, name, text)
        if self._paused_at is not None and time.monotonic() - self._paused_at > PAUSED_MAX_S and self.active:
            self.release(silent=True)

    def on_event(self, kind: str, name: str, text: str = "") -> None:
        if name in ("artist", "title", "client"):
            self._info[kind][name] = display(text, 200)
            if name != "client" and self.active == kind:
                self._show_title()
        elif name == "begin":
            if self.active != kind and self.enabled(kind):
                self._begin(kind)
        elif name == "end":
            self._info[kind] = {}
            if self.active == kind:
                time.sleep(1.0)  # what mpv still holds
            with self._lock:
                if self.active == kind:
                    self._end(kind)
        elif self.active == kind:
            self._paused_at = time.monotonic() if name == "paused" else None

    # --- as a source -----------------------------------------------------------

    def _begin(self, kind: str) -> None:
        from backend.services.audio_verify import ensure_playback_ready  # noqa: PLC0415

        player = self.player
        player.picked_at = time.monotonic()  # someone chose it: an alarm gives way
        with player._play_lock:
            player._play_gen += 1
            player._leave_radio()  # the other receiver too: it puts back what was before it
            before = player.saved_state()
            try:
                ensure_playback_ready(self.mpv, player._cfg_get, player.install_dir)
                player.enforce_mute()
                with self._lock:
                    self.active, self._paused_at = kind, None
                    self._load(kind)
                    player._write_state(source="cast", url=audio_fifo(kind),
                                        meta={"name": KINDS[kind]["label"], "cast": kind, "before": before})
                    self._show_title()
                self.errors.pop(kind, None)
            except (MpvError, OSError) as exc:
                print(f"cast: {kind}: {exc}", flush=True)
                self.errors[kind] = display(str(exc), 200)
                with self._lock:
                    if self.active == kind:
                        self._end(kind)
                # Not here: the play lock is held, and every other play waits for it.
                threading.Thread(target=self._kick, args=(kind,), daemon=True, name=f"cast-{kind}").start()

    def _load(self, kind: str) -> None:
        raw_pcm_options(self.player, True, RATE)
        self.mpv.set_property("options/demuxer-max-bytes", BUFFER)
        self.mpv.load(audio_fifo(kind), "replace")
        self.mpv.pause(False)
        self.player.refresh_audio_filters()

    def resume(self) -> bool:
        """After mpv or the speaker was gone: go on, if the phone still sends."""
        with self._lock:
            if self.active is None:
                return False
            self._load(self.active)
            self._show_title()
            return True

    def _show_title(self) -> None:
        if self.active is None:
            return
        info = self._info[self.active]
        text = " - ".join(x for x in (info.get("artist"), info.get("title")) if x)
        try:
            self.mpv.set_property("force-media-title", text or KINDS[self.active]["label"])
        except (MpvError, OSError):
            pass

    def _normal(self) -> None:
        """mpv as other sources need it, and the state from before the phone."""
        self.active = self._paused_at = None
        saved = self.player.saved_state()
        if saved.get("source") == "cast":
            before = (saved.get("meta") or {}).get("before")
            self.player._put_state(before if isinstance(before, dict) else {})
        try:
            raw_pcm_options(self.player, False)
            self.player.refresh_audio_filters()
        except (MpvError, OSError):
            pass

    def _end(self, kind: str) -> None:
        """The phone is done: silent, as after a Stop."""
        self.player.note_stop()
        try:
            if self.mpv.get_property_safe("path") == audio_fifo(kind):
                self.mpv.stop()
        except (MpvError, OSError):
            pass
        self._normal()

    def release(self, silent: bool = False) -> None:
        """Something else plays, or Stop: let the phone go."""
        with self._lock:
            kind = self.active
            if kind is None:
                return
            if silent:
                self._end(kind)
            else:
                self._normal()
        threading.Thread(target=self._kick, args=(kind,), daemon=True, name=f"cast-{kind}").start()

    def _kick(self, kind: str) -> None:
        self._run("systemctl", "try-restart", unit(kind))
        self._info[kind] = {}
        try:  # what it left behind would be the first thing heard next time
            while self.active != kind and os.read(self._pipes[kind][0], 65536):
                pass
        except (OSError, KeyError):
            pass

    def adopt(self) -> None:
        """After a restart of the backend: mpv and the receiver went on."""
        saved = self.player.saved_state()
        path = self.mpv.get_property_safe("path") if self.mpv.available() else None
        kind = next((k for k in KINDS if path == audio_fifo(k)), None)
        if kind and self.enabled(kind) and saved.get("source") == "cast":
            self.active = kind
            title = str(self.mpv.get_property_safe("force-media-title") or "")
            self._info[kind] = {"title": "" if title == KINDS[kind]["label"] else title}
        elif kind:
            self._end(kind)
        elif saved.get("source") == "cast":  # a power cut while a phone was playing
            self.player.note_stop()
            self._normal()

    # --- for the page ----------------------------------------------------------

    def brief(self) -> dict | None:
        kind = self.active
        if kind is None:
            return None
        info = self._info[kind]
        return {"kind": kind, "label": KINDS[kind]["label"], "client": info.get("client") or "", "paused": self._paused_at is not None}

    def status(self) -> dict:
        out = {}
        for kind, k in KINDS.items():
            on = self.enabled(kind)
            out[kind] = {"label": k["label"], "enabled": on, "installed": self.installed(kind),
                         "installing": kind in self._busy, "error": self.errors.get(kind)}
        return {"name": self.hostname(), "kinds": out}
