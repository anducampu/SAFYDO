"""Every setting in one file, and back. See docs/backup.md.

The file is a zip: manifest.json, one JSON per kind of data, and the station
logos. It never holds a password, key or cookie: the API is open to the LAN, so
whoever can press Backup could read them. The names of what is left out are in
the docs and in the UI.

A restore is checked here, kept aside, and applied while the backend starts,
before any service has read its files (a running service would write its own copy
over them when it stops). A power cut on the way applies it again. What was there
before is kept as before.zip, for Undo. A box's switches for boards on the GPIO
header are never touched: they can drive pins that another board uses.
"""

from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from backend.services import codec_zero, file_playlists, files, health, links, mqtt_bridge, recorder, restream
from backend.services import schedules, songs, station_lookup, stream_settings, timers
from backend.services.loudness import SAMPLES
from backend.services.radio import valid_khz
from backend.services.station_sync import store_named_logo
from backend.textsafe import display

FORMAT = 1
MAX_UPLOAD = 64 * 1024 * 1024
MAX_JSON = 8 * 1024 * 1024
MAX_ENTRIES = 3000
SETTLE_S = 60
MAX_TRIES = 2  # an apply that takes the backend down must not do so for ever

GROUPS = {
    "stations": "Stations and logos",
    "songs": "Liked songs",
    "links": "Web links and their playlists",
    "files": "File playlists and network drives",
    "radio": "FM presets and scanned stations",
    "utilities": "Alarms, scheduled recordings, timezone",
    "equalizer": "Equalizer",
    "settings": "Player settings",
    "mqtt": "MQTT",
    "hardware": "This box's own setup",
}

# player.yaml: only what is named here goes out or comes in.
SETTINGS = {
    "equalizer": ("audio.eq_enabled",),
    "settings": (
        "audio.volume_follow_hardware", "audio.resume_on_boot", "audio.rewind_minutes", "audio.output_buffer",
        "modules.*", "ui.*", "recording.*", "stream.*", "loudness.*", "health.*",
        "bluetooth.auto_reconnect", "bluetooth.autoconnect_strategy", "bluetooth.codec_prime_on_connect",
        "bluetooth.wedge_reboot", "network.captive_portal_enabled", "radio.resume_on_boot", "radio.rds_region",
        "sources.radiobrowser.enabled", "sources.jamendo.enabled",
    ),
    "hardware": (
        "usb_audio.*", "hdmi.level_db", "outputs.*", "codec_zero.*", "leds.brightness", "ledmatrix.*", "inky.*", "lcdplate.*", "fmtx.*",
        "station_sync.*", "restream.*",
    ),
}
# The switches that put a board or a transmitter to work, consents, and the
# volume (a restore must not make the room loud).
NEVER = {
    "codec_zero.line_out", "codec_zero.speaker", "codec_zero.line_in", "codec_zero.mic",
    "ledmatrix.enabled", "inky.enabled", "lcdplate.enabled", "fmtx.on_boot", "restream.enabled", "fmtx.notice_accepted_at", "outputs.wired_volume",
}
LIMITS = {
    "audio.rewind_minutes": (0, 120), "leds.brightness": (0.01, 1.0), "usb_audio.level_db": (-120, 30),
    "usb_audio.pan": (-100, 100), "hdmi.level_db": (-60, 0),
}
PATTERNS = {
    "usb_audio.device": r"([0-9a-f]{4}:[0-9a-f]{4})?",
    "station_sync.host": r"[A-Za-z0-9._:\[\]-]{0,253}",
    "bluetooth.autoconnect_strategy": r"strongest|primary",
    "radio.rds_region": r"[EU]",
}
DRIVE_OPTION_RE = re.compile(
    r"(vers|nfsvers|sec|port|timeo|retrans|rsize|wsize|iocharset)=[A-Za-z0-9.-]+|nolock|noserverino|tcp|udp")
ID_RE = re.compile(r"[A-Za-z0-9_-]{1,64}")


class BackupError(ValueError):
    pass


def _allowed(key: str) -> str | None:
    if key in NEVER:
        return None
    for group, names in SETTINGS.items():
        if key in names or f"{key.split('.', 1)[0]}.*" in names:
            return group
    return None


def _leaves(node: dict, prefix: str = ""):
    for k, v in node.items():
        if isinstance(v, dict):
            yield from _leaves(v, f"{prefix}{k}.")
        elif isinstance(v, (str, int, float, bool)):
            yield f"{prefix}{k}", v


def _setting(key: str, value: Any, now: Any) -> Any:
    """The value as this box would store it, or ValueError. `now` is what it has
    (its type is the wanted one)."""
    if key.startswith("fmtx."):  # numbers and words mixed; fmtx.settings() checks each one
        now, value = "", str(value).lower() if isinstance(value, bool) else value
    if isinstance(value, str) and not isinstance(now, str):
        low = value.strip().lower()
        value = low == "true" if low in ("true", "false") else float(low)
    if isinstance(now, bool) or isinstance(value, bool):
        if not isinstance(value, bool) or not (isinstance(now, bool) or str(now).lower() in ("true", "false")):
            raise ValueError(key)
        return value
    if isinstance(now, (int, float)):
        if not math.isfinite(value):
            raise ValueError(key)
        if key in LIMITS:
            value = max(LIMITS[key][0], min(LIMITS[key][1], value))
        value = int(value) if float(value).is_integer() else float(value)
    else:
        value = str(value)
        if len(value) > 300 or not value.isprintable() or not re.fullmatch(PATTERNS.get(key, ".*"), value):
            raise ValueError(key)
    section, name = key.split(".", 1)
    if section == "recording":
        recorder.validate({name: value})
    elif section == "health":
        health.validate({name: value})
    elif section == "restream":
        restream.validate({name: value})
    elif section == "stream" or key == "audio.output_buffer":
        stream_settings.validate({name: value})
    return value


def _list(raw: Any, one: Callable[[dict], dict]) -> tuple[list, int]:
    """(the entries that pass, how many didn't)."""
    if not isinstance(raw, list):
        raise BackupError("this backup is damaged")
    out, bad = [], 0
    for x in raw:
        try:
            out.append(one(x))
        except (ValueError, TypeError, KeyError, AttributeError, OverflowError):
            bad += 1
    return out, bad


def _id(raw: Any) -> str:
    if not isinstance(raw, str) or not ID_RE.fullmatch(raw):
        raise ValueError("id")
    return raw


def _number(raw: Any) -> float:
    n = float(raw or 0)
    if not math.isfinite(n):
        raise ValueError("number")
    return n


def _link(x: dict) -> dict:
    url, thumb = str(x["url"]).strip(), str(x.get("thumbnail") or "")
    platform = links.platform_of(url)
    if urlparse(url).scheme not in ("http", "https") or not platform:
        raise ValueError("url")
    return {
        "id": _id(x["id"]), "url": url, "platform": platform, "title": display(x.get("title"), 300) or url,
        "uploader": display(x.get("uploader"), 200),
        "duration": _number(x["duration"]) if x.get("duration") else None,
        "thumbnail": thumb if urlparse(thumb).scheme in ("http", "https") else None,
        "is_live": bool(x.get("is_live")),
        "playlist_count": int(x["playlist_count"]) if x.get("playlist_count") else None,
        "added_at": int(_number(x.get("added_at"))),
    }


def _playlist(x: dict) -> dict:
    return {
        "id": _id(x["id"]), "name": display(x.get("name"), 80) or "Playlist", "shuffle": bool(x.get("shuffle")),
        "loop": bool(x.get("loop")), "created_at": int(_number(x.get("created_at"))),
    }


def _media_path(raw: Any) -> str:
    """As file_playlists.check_path, but the drive may be unplugged now."""
    p = Path(raw)
    if (
        not p.is_absolute() or ".." in p.parts or "\0" in raw or len(raw) > 4096
        or not any(p.is_relative_to(r) for r in file_playlists._media_roots())
        or p.suffix.lower() not in files.AUDIO_EXTENSIONS
    ):
        raise ValueError("path")
    return str(p)


def _drive_options(raw: Any) -> str:
    return ",".join(o for o in str(raw or "").split(",") if DRIVE_OPTION_RE.fullmatch(o.strip()))


def _drive(x: dict) -> dict:
    out = {k: str(x.get(k) or "").strip() for k in ("id", "label", "type", "host", "share", "username", "domain", "options")}
    if (
        not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", out["id"]) or out["id"] == "usb" or out["type"] not in ("smb", "nfs")
        or not files._HOST_RE.match(out["host"]) or not files._SHARE_RE.match(out["share"])
        or any(files._SAFE_LINE.search(out[k]) for k in ("username", "domain", "options"))
    ):
        raise ValueError("drive")
    out["label"] = display(out["label"], 80) or out["share"]
    # mount runs as root: from a file, only options that tune the connection.
    out["options"] = _drive_options(out["options"])
    return out


def _timed(clean: Callable[[dict], dict], now: float) -> Callable[[dict], dict]:
    # changed_at: a time that has just passed must not start the moment it is restored.
    return lambda x: {**clean(x), "id": _id(x["id"]), "last_fired": _number(x.get("last_fired")), "changed_at": now}


def _measured(x: dict) -> dict:
    lufs = [_number(v) for v in x["lufs"]][-SAMPLES:]
    peak = _number(x["peak"])
    if not lufs or any(not -70 <= v <= 10 for v in lufs) or not -100 <= peak <= 20:
        raise ValueError("loudness")
    return {"lufs": lufs, "peak": peak, "at": _number(x["at"])}


def _preset(x: dict) -> dict:
    return {"name": display(x.get("name"), 40), "frequency_khz": valid_khz(x["frequency_khz"])}


def _scanned(x: dict) -> dict:
    return {
        k: display(v, 80) if isinstance(v, str) else v
        for k, v in {**x, "frequency_khz": valid_khz(x["frequency_khz"])}.items()
        if ID_RE.fullmatch(k) and (v is None or isinstance(v, (str, bool, int)))
    }


def _bands(x: dict) -> dict:
    return {"name": display(x.get("name"), 40), "bands": [max(-12.0, min(12.0, _number(b))) for b in x["bands"]][:5]}


def _write(path: Path, data: Any, mode: int = 0o644) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        mode = path.stat().st_mode & 0o7777
    except OSError:
        pass
    tmp = path.with_name(path.name + ".part")
    tmp.unlink(missing_ok=True)
    with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode), "w") as fh:
        json.dump(data, fh, indent=1, ensure_ascii=True)
        fh.flush()
        os.fsync(fh.fileno())
    tmp.replace(path)


def _read(path: Path, empty: Any) -> Any:
    try:
        got = json.loads(path.read_text())
    except (OSError, ValueError):
        return empty
    return got if isinstance(got, type(empty)) else empty


class Backup:
    def __init__(self, player, state_dir: Path, tree: Callable[[], dict], cfg_set, hostname: Callable[[], str]) -> None:
        self.player, self.state_dir, self._tree, self._cfg_set = player, state_dir, tree, cfg_set
        self._hostname = hostname
        self.dir = state_dir / "backup"
        self._lock = threading.Lock()

    # ---- The file ----

    def _settings(self) -> dict:
        tree = self._tree()
        have = dict(_leaves(tree))
        for k, v in codec_zero.DEFAULTS.items():  # not all of them are in player.yaml
            have.setdefault(f"codec_zero.{k}", v)
        return {k: v for k, v in have.items() if _allowed(k)}

    def build(self, secrets: bool = False) -> bytes:
        """secrets: only for before.zip, which never leaves the box."""
        d = self.state_dir
        streams = self.player.list_streams(include_disabled=True)
        mqtt = _read(d / "mqtt" / "settings.json", {})
        drives = _read(d / "network_drives.json", [])
        if not secrets:
            mqtt.pop("password", None)
            # password=... can be typed among the mount options.
            drives = [{**x, "options": _drive_options(x.get("options"))} for x in drives if isinstance(x, dict)]
        parts = {
            "settings": self._settings(),
            "timezone": timers.zone_name(),
            "streams": streams,
            "loudness": _read(d / "loudness.json", {}).get("stations", {}),
            "songs_liked": _read(d / "songs_liked.json", []),
            "links": _read(d / "links.json", []),
            "link_playlists": _read(d / "link_playlists.json", []),
            "file_playlists": _read(d / "file_playlists.json", []),
            "network_drives": drives,
            "radio_presets": _read(d / "radio_presets.json", []),
            "radio_stations": _read(d / "radio_stations.json", []),
            "radio_mono": _read(d / "radio_mono.json", []),
            "alarms": _read(d / "alarms.json", {}).get("alarms", []),
            "schedules": _read(d / "schedules.json", {}).get("schedules", []),
            "equalizer": _read(self.player.eq.presets_path, {}),
            "mqtt": mqtt,
        }
        out = io.BytesIO()
        with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
            z.writestr("manifest.json", json.dumps(
                {"app": "safydo", "format": FORMAT, "host": self._hostname(), "created": int(time.time())}))
            for name, data in parts.items():
                z.writestr(f"{name}.json", json.dumps(data, indent=1, ensure_ascii=True))
            for name in sorted(self._logo_names(streams)):
                try:
                    z.writestr(f"logos/{name}", (station_lookup.LOGO_DIR / name).read_bytes(), zipfile.ZIP_STORED)
                except OSError:
                    pass
        return out.getvalue()

    @staticmethod
    def _logo_names(streams: list[dict]) -> set[str]:
        names = {str(s[k]) for s in streams for k in ("logo", "eink_logo") if s.get(k)}
        return {n for n in names if station_lookup.LOGO_NAME_RE.match(n)}

    # ---- Reading one ----

    @staticmethod
    def _entry(z: zipfile.ZipFile, name: str, limit: int) -> bytes:
        with z.open(name) as fh:
            data = fh.read(limit + 1)
        if len(data) > limit:
            raise BackupError("this backup is damaged")
        return data

    def _parse(self, path: Path, secrets: bool = False) -> dict:
        """Everything in the file, checked as if typed into the UI:
        {"manifest", "data": {name: value}, "bad": {name: how many were refused}}."""
        try:
            with zipfile.ZipFile(path) as z:
                names = set(z.namelist())
                if len(z.infolist()) > MAX_ENTRIES or "manifest.json" not in names:
                    raise BackupError("not a SAFYDO backup")

                def load(name: str, empty: Any) -> Any:
                    if f"{name}.json" not in names:
                        return None
                    got = json.loads(self._entry(z, f"{name}.json", MAX_JSON))
                    if not isinstance(got, type(empty)):
                        raise BackupError("this backup is damaged")
                    return got

                manifest = load("manifest", {})
                if manifest.get("app") != "safydo":
                    raise BackupError("not a SAFYDO backup")
                if not isinstance(manifest.get("format"), int) or manifest["format"] > FORMAT:
                    raise BackupError("this backup is from a newer SAFYDO: update this one first")
                return self._clean(manifest, load, secrets)
        except (zipfile.BadZipFile, zipfile.LargeZipFile, OSError, EOFError, NotImplementedError, RuntimeError) as exc:
            raise BackupError("not a SAFYDO backup, or a damaged one") from exc
        except BackupError:
            raise
        except (ValueError, TypeError, AttributeError) as exc:  # JSON, encodings, odd shapes
            raise BackupError("this backup is damaged") from exc

    def _clean(self, manifest: dict, load: Callable, secrets: bool) -> dict:
        now = time.time()
        data: dict[str, Any] = {}
        bad: dict[str, int] = {}

        def take(name: str, one: Callable[[dict], dict], limit: int = 5000) -> None:
            raw = load(name, [])
            if raw is not None:
                data[name], bad[name] = _list(raw[:limit], one)
                bad[name] += max(0, len(raw) - limit)

        take("streams", lambda s: {**({"id": str(s["id"])[:200]} if s.get("id") else {}), **self.player.clean_stream(s)})
        take("songs_liked", songs.clean, songs.MAX_LIKED)
        take("links", _link)
        take("link_playlists", lambda p: {**_playlist(p), "link_ids": [_id(i) for i in p.get("link_ids") or []]})
        take("file_playlists", lambda p: {**_playlist(p), "paths": _list(p.get("paths") or [], _media_path)[0]})
        take("network_drives", _drive)
        take("radio_presets", _preset)
        take("radio_stations", _scanned)
        take("radio_mono", valid_khz)
        take("alarms", _timed(timers.clean_alarm, now), timers.MAX_ALARMS)
        take("schedules", _timed(schedules.clean, now), 100)

        measured = load("loudness", {})
        if measured is not None:
            data["loudness"] = {}
            for url, m in measured.items():
                try:
                    data["loudness"][url] = _measured(m)
                except (ValueError, TypeError, KeyError):
                    pass  # measured again by itself
        eq = load("equalizer", {})
        if eq:
            try:
                presets = {_id(k): _bands(v) for k, v in eq["presets"].items()}
            except (ValueError, TypeError, KeyError, AttributeError):
                presets, bad["equalizer"] = {}, 1
            if presets and all(len(p["bands"]) == 5 for p in presets.values()):
                active = eq.get("active_preset")
                data["equalizer"] = {"presets": presets, "active_preset": active if active in presets else next(iter(presets))}
        mqtt = load("mqtt", {})
        if mqtt:
            password = mqtt.pop("password", "")
            known = {k: v for k, v in mqtt.items() if k in mqtt_bridge.DEFAULTS}
            try:
                data["mqtt"] = mqtt_bridge.validate(json.loads(json.dumps(mqtt_bridge.DEFAULTS)), known)
                if secrets and isinstance(password, str):
                    data["mqtt"]["password"] = password
            except ValueError:
                bad["mqtt"] = 1
        zone = load("timezone", "")
        if zone in timers.available_timezones():
            data["timezone"] = zone
        settings = load("settings", {})
        if settings is not None:
            here, data["settings"], bad["settings"] = self._settings(), {}, 0
            for key, value in settings.items():
                if key not in here or not isinstance(value, (str, int, float, bool)):
                    continue  # a setting this version doesn't have
                try:
                    data["settings"][key] = _setting(key, value, here[key])
                except (ValueError, OverflowError):
                    bad["settings"] += 1
        return {"manifest": manifest, "data": data, "bad": bad}

    def _summary(self, got: dict) -> list[dict]:
        d, bad = got["data"], got["bad"]

        def n(name: str, one: str, many: str | None = None) -> str:
            count = len(d.get(name) or [])
            return f"{count} {one if count == 1 else many or one + 's'}" if count else ""

        def settings(group: str) -> str:
            count = sum(_allowed(k) == group for k in d.get("settings") or {})
            return f"{count} settings" if count else ""

        parts = {
            "stations": (("streams",), [n("streams", "station")]),
            "songs": (("songs_liked",), [n("songs_liked", "song")]),
            "links": (("links", "link_playlists"), [n("links", "link"), n("link_playlists", "playlist")]),
            "files": (("file_playlists", "network_drives"), [n("file_playlists", "playlist"), n("network_drives", "network drive")]),
            "radio": (("radio_presets", "radio_stations"), [n("radio_presets", "preset"), n("radio_stations", "scanned station")]),
            "utilities": (("alarms", "schedules", "timezone"), [
                n("alarms", "alarm"), n("schedules", "scheduled recording"), str(d.get("timezone") or "")]),
            "equalizer": (("equalizer",), [n("equalizer", "") and f"{len(d['equalizer']['presets'])} presets"]),
            "settings": (("settings",), [settings("settings")]),
            "mqtt": (("mqtt",), [d["mqtt"].get("host") or "no broker set" if "mqtt" in d else ""]),
            "hardware": (("settings",), [settings("hardware")]),
        }
        out = []
        for group, (names, texts) in parts.items():
            if not any(name in d for name in names):
                continue
            refused = 0 if group == "hardware" else sum(bad.get(name, 0) for name in names)
            out.append({
                "id": group, "label": GROUPS[group], "detail": ", ".join(t for t in texts if t) or "empty",
                "refused": refused, "empty": not any(texts),
            })
        return out

    # ---- From the UI ----

    def _state(self) -> dict:
        return _read(self.dir / "state.json", {})

    def _save_state(self, state: dict) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        _write(self.dir / "state.json", state, 0o600)

    def status(self) -> dict:
        s = self._state()
        undo = s.get("undo") if (self.dir / "before.zip").is_file() else None
        return {"undo": undo, "last": s.get("last"), "pending": bool(s.get("pending")), "groups": GROUPS}

    def new_upload(self) -> Path:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)
        for old in self.dir.glob("upload-*.part"):  # given up on halfway
            try:
                if time.time() - old.stat().st_mtime > 600:
                    old.unlink(missing_ok=True)
            except FileNotFoundError:
                pass  # another upload just finished with it
        return self.dir / f"upload-{os.urandom(6).hex()}.part"

    def check(self, upload: Path) -> dict:
        """What is in it. The file is kept for restore(), named by its token."""
        with self._lock:
            got = self._parse(upload)
            upload.replace(self.dir / "upload.zip")
            host = display(got["manifest"].get("host"), 63)
            same = host == self._hostname()
            groups = self._summary(got)
            for g in groups:
                g["selected"] = not g["empty"] and (same or g["id"] != "hardware")
            created = got["manifest"].get("created")
            return {
                "token": self._token(self.dir / "upload.zip"), "host": host, "same_host": same,
                "created": created if isinstance(created, int) else None, "groups": groups,
            }

    @staticmethod
    def _token(path: Path) -> str:
        h = hashlib.sha256()
        with open(path, "rb") as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b""):
                h.update(chunk)
        return h.hexdigest()

    def restore(self, token: str, groups: list[str], playing: bool = False) -> None:
        """Sets it up; apply_pending() does it at the next start."""
        wanted = [g for g in GROUPS if g in groups]
        if not wanted:
            raise BackupError("choose what to restore")
        with self._lock:
            upload = self.dir / "upload.zip"
            if not upload.is_file() or self._token(upload) != token:
                raise BackupError("choose the file again")
            self._stage(upload, wanted, False, playing)

    def undo(self, playing: bool = False) -> None:
        with self._lock:
            undo = self.status()["undo"]
            if not undo:
                raise BackupError("there is nothing to undo")
            self._stage(self.dir / "before.zip", undo["groups"], True, playing)

    def _stage(self, source: Path, groups: list[str], local: bool, playing: bool) -> None:
        state = self._state()
        if state.get("pending"):
            raise BackupError("a restore is already on its way")
        now_ = self.build(secrets=True)
        tmp = self.dir / "before.part"
        tmp.unlink(missing_ok=True)
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
            fh.write(now_)
            fh.flush()
            os.fsync(fh.fileno())
        # Only now: on a full card the write above fails, and Undo must survive it.
        source.replace(self.dir / "restoring.zip")
        tmp.replace(self.dir / "before.zip")
        state["pending"] = {"groups": groups, "local": local, "tries": 0, "playing": playing, "undo_was": state.get("undo")}
        state["undo"] = {"at": int(time.time()), "groups": groups, "redo": local}
        self._save_state(state)

    def sound_coming_back(self) -> bool:
        """A restore a moment ago, and what played then is still starting."""
        last = self._state().get("last") or {}
        return bool(last.get("playing")) and 0 <= time.time() - last["at"] < SETTLE_S

    def cancel(self) -> None:
        """The restart could not be asked for: Undo is as it was, where it can be."""
        with self._lock:
            state = self._state()
            pending = state.pop("pending", None) or {}
            state.pop("undo", None)
            if pending.get("local"):
                (self.dir / "restoring.zip").replace(self.dir / "before.zip")
                state["undo"] = pending["undo_was"]
            (self.dir / "restoring.zip").unlink(missing_ok=True)
            self._save_state(state)

    # ---- At start ----

    def apply_pending(self) -> None:
        state = self._state()
        pending = state.get("pending")
        if not pending:
            return
        pending["tries"] += 1
        error, notes = "", []
        if pending["tries"] > MAX_TRIES:
            error = "the restore did not finish"
        else:
            self._save_state(state)
            try:
                notes = self._apply(set(pending["groups"]), pending["local"])
            except Exception as exc:  # noqa: BLE001 — the player must start whatever the file holds
                print(f"backup: {exc!r}", flush=True)
                error = display(str(exc), 200) or type(exc).__name__
        state.pop("pending")
        state["last"] = {"at": int(time.time()), "groups": pending["groups"], "undo": pending["local"],
                         "error": error or None, "notes": notes, "playing": bool(pending.get("playing"))}
        self._save_state(state)
        (self.dir / "restoring.zip").unlink(missing_ok=True)

    def _apply(self, groups: set[str], local: bool) -> list[str]:
        path, d = self.dir / "restoring.zip", self.state_dir
        data = self._parse(path, secrets=local)["data"]
        notes: list[str] = []

        def put(group: str, name: str, wrap: str | None = None) -> None:
            if group in groups and name in data:
                _write(d / f"{name}.json", {wrap: data[name]} if wrap else data[name])

        if "stations" in groups and "streams" in data:
            self._logos(path, data["streams"])
            self.player.replace_streams(data["streams"])
            if data.get("loudness"):
                here = _read(d / "loudness.json", {}).get("stations", {})
                _write(d / "loudness.json", {"stations": {**data["loudness"], **here}})
        put("songs", "songs_liked")
        put("links", "links")
        put("links", "link_playlists")
        put("files", "file_playlists")
        if "files" in groups and data.get("network_drives"):
            # Only added: one that is here has its password here.
            here = _read(d / "network_drives.json", [])
            new = [x for x in data["network_drives"] if x["id"] not in {h.get("id") for h in here}]
            if new:
                _write(d / "network_drives.json", here + new)
            for x in new:
                if x["username"] and x["type"] == "smb":
                    notes.append(f'Network drive "{x["label"]}" needs its password: remove it and add it again with the same name.')
        for name in ("radio_presets", "radio_stations", "radio_mono"):
            put("radio", name)
        put("utilities", "alarms", "alarms")
        put("utilities", "schedules", "schedules")
        if "utilities" in groups and data.get("timezone") and data["timezone"] != timers.zone_name():
            try:
                timers.set_zone(data["timezone"])
            except (ValueError, OSError) as exc:
                notes.append(f"The timezone was not set: {display(str(exc), 100)}")
        if "equalizer" in groups and "equalizer" in data:
            self.player.eq._save(data["equalizer"])
        for key, value in (data.get("settings") or {}).items():
            if _allowed(key) in groups:
                self._cfg_set(key, str(value).lower() if isinstance(value, bool) else str(value))
        if "mqtt" in groups and "mqtt" in data:
            notes += self._mqtt(data["mqtt"], local)
        return notes

    def _logos(self, path: Path, streams: list[dict]) -> None:
        with zipfile.ZipFile(path) as z:
            have = set(z.namelist())
            for name in self._logo_names(streams):
                if f"logos/{name}" in have and not (station_lookup.LOGO_DIR / name).is_file():
                    try:
                        store_named_logo(name, self._entry(z, f"logos/{name}", station_lookup.MAX_IMAGE_BYTES))
                    except (BackupError, zipfile.BadZipFile, OSError):
                        continue  # the station shows its initials

    def _mqtt(self, new: dict, local: bool) -> list[str]:
        notes = []
        file = self.state_dir / "mqtt" / "settings.json"
        here = _read(file, {})
        # What was allowed or typed here was meant for this broker, reached this way.
        same = all(here.get(k, mqtt_bridge.DEFAULTS[k]) == new[k] for k in (
            "host", "port", "username", "security", "tls_version", "transport", "ws_path", "base_topic"))
        if not local:
            # A file may not hand out rights that are off by default (shutting the
            # box down, calling anything), nor pass them on to another broker.
            now = here.get("commands") if isinstance(here.get("commands"), dict) else {}
            for group, (label, default) in mqtt_bridge.GROUPS.items():
                if new["commands"][group] and not default and not (same and now.get(group) is True):
                    new["commands"][group] = False
                    notes.append(f'MQTT commands "{label}" were left off. Switch them on in Settings → MQTT if you want them.')
        if "password" not in new:
            new["password"] = here.get("password", "") if same else ""
        file.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(file.parent, 0o700)
        _write(file, new, 0o600)
        if new["username"] and not new["password"]:
            notes.append("Enter the MQTT password again (Settings → MQTT).")
        return notes
