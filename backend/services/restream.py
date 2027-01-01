"""Sending out what plays: to an Icecast server, or straight to players on the
network. See docs/restream.md.

This is the backend's side: the settings, and telling the engine
(restream_engine.py, a service of its own) what plays. The engine gets the audio
from the source itself, not from the speaker's side: volume, mute and the choice
of outputs never reach the listeners.
"""

from __future__ import annotations

import grp
import json
import os
import re
import secrets
import shutil
import socket
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import unquote
from xml.sax.saxutils import escape

from backend.services import station_lookup as lookup
from backend.textsafe import display

RUN = Path("/run/audio-player/restream")
UNIT = "audio-player-restream.service"
ICECAST_UNIT = "audio-player-icecast.service"
ICECAST = Path("/usr/bin/icecast2")
FDK = ("/usr/local/lib/libfdk-aac.so.2", "/usr/lib/arm-linux-gnueabihf/libfdk-aac.so.2", "/usr/lib/aarch64-linux-gnu/libfdk-aac.so.2")
POLL_S = 1.0
SEEK_S = 3.0  # the position is this far from where it should be: somebody jumped

# id: (what people call it, lowest and highest kbps, the usual one)
FORMATS = {
    "mp3": ("MP3", 64, 320, 192),
    "opus": ("Opus", 32, 256, 128),
    "aac": ("AAC", 64, 320, 160),
    "he-aac": ("HE-AAC", 32, 128, 64),
    "he-aac-v2": ("HE-AAC v2", 16, 56, 40),
    "vorbis": ("Ogg Vorbis", 64, 320, 160),
    "flac": ("FLAC", 0, 0, 0),
}
# What a source may arrive in and leave in, untouched (mpv's codec names).
COPIED = {"mp3", "aac", "opus", "vorbis", "flac"}
DEFAULTS: dict[str, Any] = {
    "enabled": False, "server": "direct", "port": 8010, "mount": "/live", "format": "auto", "bitrate": 192,
    "encode_format": "mp3", "name": "", "eq": False,
    "host": "", "host_port": 8000, "username": "source", "tls": "none", "public": False,
}
CHOICES = {
    "server": ("direct", "internal", "external"), "format": ("auto", *FORMATS), "encode_format": tuple(FORMATS),
    "tls": ("none", "verify", "noverify"),
}
TAKEN_PORTS = {22, 53, 80, 443, 8000}


def fdk() -> str | None:
    return next((p for p in FDK if os.path.exists(p)), None)


def available() -> list[str]:
    return [f for f in FORMATS if fdk() or not f.startswith("he-aac")]


def validate(raw: dict) -> dict:
    out: dict[str, Any] = {}
    for k, v in raw.items():
        if k not in DEFAULTS:
            raise ValueError(f"unknown setting: {display(str(k), 40)}")
        if k in ("enabled", "eq", "public"):
            if not isinstance(v, bool):
                raise ValueError(f"{k} is on or off")
        elif k in CHOICES:
            if v not in CHOICES[k]:
                raise ValueError(f"{k} is one of {', '.join(CHOICES[k])}")
        elif k in ("port", "host_port", "bitrate"):
            if isinstance(v, bool) or not isinstance(v, (int, float)) or int(v) != v:
                raise ValueError(f"{k} is a number")
            v = int(v)
            if k == "bitrate" and not 0 <= v <= 320:
                raise ValueError("the bitrate goes up to 320 kbps")
            if k == "port" and (not 1024 <= v <= 65535 or v in TAKEN_PORTS):
                raise ValueError("choose a port from 1024 to 65535, other than 8000")
            if k == "host_port" and not 1 <= v <= 65535:
                raise ValueError("a port goes from 1 to 65535")
        else:
            v = str(v).strip()
            if k == "mount":
                v = "/" + v.lstrip("/")
                if not re.fullmatch(r"/[A-Za-z0-9._~-]{1,60}(/[A-Za-z0-9._~-]{1,60}){0,3}", v) or "/." in v or v.startswith("/admin"):
                    raise ValueError("the address part is letters, digits, dots and dashes, like /live")
            elif k == "host" and not re.fullmatch(r"([A-Za-z0-9]([A-Za-z0-9.-]{0,251}[A-Za-z0-9])?)?|[0-9A-Fa-f:]{2,45}", v):
                raise ValueError("write only the server's name or IP address")
            elif k == "username" and not re.fullmatch(r"[\x21-\x39\x3b-\x7e]{1,64}", v):
                raise ValueError("the username has a character a server won't take")
            elif k == "name" and (len(v) > 80 or display(v, 80) != v):
                raise ValueError("the name is too long")
        out[k] = v
    return out


def bitrate_for(fmt: str, kbps: int) -> int:
    _label, low, high, usual = FORMATS[fmt]
    return usual if not low or not kbps else max(low, min(high, kbps))


def edl_url(path: str) -> str | None:
    """yt-dlp's answer reaches mpv as an edl:// list for some sites; the length
    before each address says where it ends."""
    for m in re.finditer(r"%(\d{1,5})%", path):
        inner = path[m.end():m.end() + int(m[1])]
        if inner.startswith(("http://", "https://")):
            return inner
    return None


def icecast_config(settings: dict, passwords: dict) -> str:
    return f"""<icecast>
  <location>home</location><admin>nobody</admin>
  <limits><clients>40</clients><sources>2</sources><queue-size>1048576</queue-size>
    <client-timeout>30</client-timeout><header-timeout>15</header-timeout><source-timeout>10</source-timeout>
    <burst-size>65535</burst-size></limits>
  <authentication><source-password>{escape(passwords['source'])}</source-password>
    <relay-password>{escape(passwords['relay'])}</relay-password>
    <admin-user>admin</admin-user><admin-password>{escape(passwords['admin'])}</admin-password></authentication>
  <hostname>{escape(socket.gethostname())}.local</hostname>
  <listen-socket><port>{settings['port']}</port></listen-socket>
  <fileserve>0</fileserve>
  <paths><basedir>/usr/share/icecast2</basedir><logdir>/run/safydo-icecast</logdir>
    <webroot>/usr/share/icecast2/web</webroot><adminroot>/usr/share/icecast2/admin</adminroot>
    <alias source="/" destination="/status.xsl"/></paths>
  <logging><accesslog>access.log</accesslog><errorlog>error.log</errorlog><loglevel>2</loglevel><logsize>200</logsize></logging>
</icecast>
"""


class Restream:
    def __init__(self, player, radio, state_dir: Path, cfg_get: Callable, cfg_set: Callable, run_dir: Path = RUN) -> None:
        self.player, self.radio = player, radio
        self._cfg_get, self._cfg_set, self.run = cfg_get, cfg_set, run_dir
        self.secret_file = state_dir / "restream.json"
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self._last: dict | None = None  # the source as the engine knows it
        self._seen: dict | None = None  # position and time of the last look
        self._seq = int(time.time())  # goes on rising over a backend restart
        self._lan: tuple[str, str | None, float] = ("", None, 0.0)
        self.last_error = ""

    # ---- settings ----

    def settings(self) -> dict:
        out = {}
        for k, default in DEFAULTS.items():
            v = self._cfg_get(f"restream.{k}")
            try:
                if isinstance(default, bool):
                    v = v if isinstance(v, bool) else str(v).lower() == "true"
                elif isinstance(default, int):
                    v = int(v)
                out[k] = validate({k: default if v is None else v})[k]
            except (ValueError, TypeError):
                out[k] = default
        return out

    def _secrets(self) -> dict:
        try:
            raw = json.loads(self.secret_file.read_text())
            return raw if isinstance(raw, dict) else {}
        except (OSError, ValueError):
            return {}

    @staticmethod
    def _place(s: dict) -> list:
        return [s["host"].lower(), s["host_port"], s["tls"]]

    def _password(self, s: dict) -> str:
        """Only for the server it was entered for: another address, port or
        encryption (a restored backup too) needs it entered again."""
        kept = self._secrets()
        return kept.get("password", "") if kept.get("password_for") == self._place(s) else ""

    def _write(self, path: Path, text: str, group: str | None = None) -> None:
        tmp = path.with_name(path.name + ".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
        with open(fd, "w") as fh:
            fh.write(text)
        if group:
            os.chown(tmp, -1, grp.getgrnam(group).gr_gid)
            os.chmod(tmp, 0o640)
        tmp.replace(path)

    def update(self, patch: dict) -> dict:
        patch = dict(patch)
        password = patch.pop("password", None)
        if password is not None and (not isinstance(password, str) or not re.fullmatch(r"[^\x00-\x1f\x7f]{0,200}", password)):
            raise ValueError("the password has a character a server won't take")
        with self._lock:
            new = validate(patch)
            now = {**self.settings(), **new}
            if "bitrate" in new or "format" in new or "encode_format" in new:
                fmt = now["encode_format"] if now["format"] == "auto" else now["format"]
                if fmt not in available():
                    raise ValueError(f"{FORMATS[fmt][0]} is not available on this box")
                new["bitrate"] = bitrate_for(fmt, now["bitrate"])
            if now["enabled"]:
                if now["server"] == "external" and not now["host"]:
                    raise ValueError("write the Icecast server's address first")
                if now["server"] == "internal" and not ICECAST.exists():
                    raise ValueError("Icecast is not installed on this box: run install.sh")
            if password is not None:
                self._write(self.secret_file, json.dumps({**self._secrets(), "password": password, "password_for": self._place(now)}))
            for k, v in new.items():
                self._cfg_set(f"restream.{k}", v)
            self.last_error = ""
            self._apply(changed=True)
        return self.status()

    # ---- the services ----

    @staticmethod
    def _systemctl(*args: str) -> bool:
        return subprocess.run(["systemctl", *args], capture_output=True, timeout=30, check=False).returncode == 0

    def _apply(self, changed: bool) -> None:
        s = self.settings()
        if not s["enabled"]:
            self._systemctl("stop", UNIT, ICECAST_UNIT)
            return
        self.run.mkdir(parents=True, exist_ok=True)
        os.chmod(self.run, 0o711)
        internal = s["server"] == "internal"
        kept = self._secrets()
        if internal and not all(isinstance(kept.get(k), str) for k in ("source", "relay", "admin")):
            kept = {**kept, **{k: secrets.token_urlsafe(24) for k in ("source", "relay", "admin")}}
            self._write(self.secret_file, json.dumps(kept))
        if internal:
            text, path = icecast_config(s, kept), self.run / "icecast.xml"
            try:
                same = path.read_text() == text
            except OSError:
                same = False
            if not same:
                self._write(path, text, "icecast")
            self._systemctl("start" if same else "restart", ICECAST_UNIT)
        else:
            self._systemctl("stop", ICECAST_UNIT)
        engine = {**s, "name": s["name"] or f"Safydo ({socket.gethostname()})", "password": self._password(s)}
        if internal:
            engine |= {"host": "127.0.0.1", "host_port": s["port"], "username": "source", "tls": "none", "password": kept["source"],
                       "public": False}
        text, path = json.dumps(engine), self.run / "config.json"
        try:
            changed = changed and path.read_text() != text
        except OSError:
            changed = True
        self._write(path, text)
        if not self._systemctl("restart" if changed else "start", UNIT):
            self.last_error = "The service that sends the stream did not start"

    # ---- what plays ----

    def _get(self, name: str) -> Any:
        return self.player.mpv.get_property_safe(name)

    def _is_lan(self, url: str) -> bool:
        # Only a lookup that failed is asked again. An answer stays: a public name
        # that later points into the LAN must not be trusted there.
        if self._lan[0] != url or (self._lan[1] is None and time.monotonic() - self._lan[2] > 60):
            self._lan = (url, lookup.host_kind(url), time.monotonic())
        return self._lan[1] == "lan"

    def _filters(self, eq_on: bool) -> list[str]:
        eq = self.player.eq
        out = eq.build_filter_chain(viz_active=False) if eq_on else list(eq.pre_filters)
        gain = self.player._gains.get("loudness", 0.0)
        return [*out, *([f"volume={gain:.1f}dB"] if gain else [])]

    def look(self, eq_on: bool) -> dict | None:
        """What plays now, as the engine needs it. None: nothing."""
        from backend.services import cast, codec_zero, radio

        path = self._get("path") if self.player.mpv.available() else None
        if not isinstance(path, str) or not path or self._get("idle-active"):
            return None
        params = self._get("audio-params") or {}
        src: dict[str, Any] = {
            "path": path, "paused": bool(self._get("pause")), "filters": self._filters(eq_on), "start": 0.0,
            "codec": str(self._get("audio-codec-name") or ""), "rate": params.get("samplerate"), "channels": params.get("channel-count"),
            "title": self._title(path),
        }
        if path == str(radio.FIFO):
            tuner = self.radio.tuner
            return {**src, "kind": "fm", "pcm": tuner.shared_pcm, "sample": tuner.pcm_format, "codec": "", "live": True}
        if path == codec_zero.FIFO:
            return {**src, "kind": "input", "codec": "", "live": True}
        if cast.is_cast(path):  # a phone's sound stays on the box
            return {**src, "kind": "none", "live": True}
        if path.startswith("/"):
            src.update(kind="file", live=False)
        else:
            url, link = path, not path.startswith(("http://", "https://"))
            if link:
                url = str(self._get("stream-path") or "")
                if url.startswith("edl://"):
                    url = edl_url(url) or ""
            if not url.startswith(("http://", "https://")):
                return {**src, "kind": "none", "live": True}
            headers = [h for h in self._get("http-header-fields") or [] if isinstance(h, str) and not re.search(r"[\r\n]", h)]
            src.update(kind="url", url=url, live=self.player._is_live(), agent=str(self._get("user-agent") or "libmpv"),
                       headers=headers, public=link or not self._is_lan(url))
        if not src["live"]:
            pos = self._get("time-pos")
            src["start"] = round(max(0.0, float(pos)), 1) if isinstance(pos, (int, float)) else 0.0
            speed = self._get("eof-reached")
            src["paused"] = src["paused"] or speed is True
        return src

    def _title(self, path: str) -> str:
        meta = self.player.saved_state().get("meta") or {}
        """The song. Never mpv's stand-in for a missing one: the end of the
        address, which can hold somebody's key."""
        if path.startswith(("http://", "https://")):
            tags = self._get("metadata")
            tags = {str(k).lower(): v for k, v in tags.items()} if isinstance(tags, dict) else {}
            title = tags.get("icy-title") or tags.get("title")
        else:
            title = self._get("media-title")
        name = display(meta.get("name") or meta.get("title") or "", 120)
        if not isinstance(title, str) or not title or title in path or title in unquote(path):
            return name or (display(Path(path).stem, 120) if path.startswith("/") else "")
        return display(title, 200)

    def tick(self) -> None:
        now = time.monotonic()
        src = self.look(self.settings()["eq"])
        old, seen = self._last, self._seen
        same = ("path", "filters", "kind", "agent", "headers", "public")
        if src is None:
            new = None
        else:
            fresh = old is None or any(old.get(k) != src.get(k) for k in same)
            if not fresh and not src["live"] and not src["paused"]:
                # Resumed after a pause, or a jump: the engine starts over from there.
                fresh = old["paused"] or (seen is not None and abs(src["start"] - seen["pos"] - (now - seen["at"])) > SEEK_S)
            self._seen = {"pos": src["start"], "at": now}
            if fresh:
                self._seq += 1
                # The next file came by itself: the engine plays the last one out first.
                src["follows"] = bool(old and not old["live"] and not src["live"] and src["start"] < SEEK_S and old["path"] != src["path"])
                new = {**src, "seq": self._seq, "at": now}
            else:
                # The codec is known a moment after the path.
                new = {**old, **{k: src[k] for k in ("paused", "title", "codec", "rate", "channels")}}
        if new != old or not (self.run / "source.json").exists():
            self._write(self.run / "source.json", json.dumps(new))
            self._last = new

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            first, on = True, False
            while True:
                try:
                    with self._lock:
                        on = self.settings()["enabled"]
                        if first:  # off as well: a restored backup may have switched it off
                            self._apply(changed=True)
                            first = False
                    if on:
                        self.tick()
                except Exception as exc:  # noqa: BLE001 - mpv restarting, or a DNS hiccup
                    print(f"restream: {type(exc).__name__}: {exc}", flush=True)
                time.sleep(POLL_S if on else 3)

        self._thread = threading.Thread(target=loop, daemon=True, name="restream")
        self._thread.start()

    # ---- for the page ----

    def _engine(self) -> dict:
        try:
            raw = json.loads((self.run / "status.json").read_text())
            return raw if time.time() - raw["at"] < 10 else {}
        except (OSError, ValueError, KeyError, TypeError):
            return {}

    def brief(self) -> dict | None:
        """For the header. None: off."""
        if not self.settings()["enabled"]:
            return None
        e = self._engine()
        return {"state": e.get("state", "starting"), "listeners": e.get("listeners"), "sending": e.get("sending", "")}

    def status(self) -> dict:
        s = self.settings()
        host = socket.gethostname().split(".")[0]
        if s["server"] == "external":
            name = f"[{s['host']}]" if ":" in s["host"] else s["host"]
            url = f"{'http' if s['tls'] == 'none' else 'https'}://{name}:{s['host_port']}{s['mount']}" if s["host"] else ""
        else:
            url = f"http://{host}.local:{s['port']}{s['mount']}"
        e = self._engine() if s["enabled"] else {}
        return {
            "settings": s, "url": url, "password_set": bool(self._password(s)),
            "formats": [{"id": f, "name": FORMATS[f][0], "min": FORMATS[f][1], "max": FORMATS[f][2], "usual": FORMATS[f][3]}
                        for f in available()],
            "icecast": ICECAST.exists(), "ready": shutil.which("ffmpeg") is not None,
            "state": e.get("state", "starting") if s["enabled"] else "off", "sending": e.get("sending", ""),
            "original": bool(e.get("original")), "listeners": e.get("listeners"), "error": self.last_error or e.get("error", ""),
        }
