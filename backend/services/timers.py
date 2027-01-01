"""Sleep timer and alarms (docs/alarms.md).

Sleep: the music fades out over the last minute and stops (or stops at once, or
the box shuts down after it). Alarm: at a time
of day a station, FM or playlist starts quietly and rises to the set volume.

An alarm has to make a sound. It goes down a list until something is really
playing: its source, its backup, a chime made on the box. With no output (the
speaker is off) it keeps trying until its time runs out. It watches what it
started, so a stream that dies while ringing moves on to the next.

The fades use mpv's volume-gain (PlayerService.set_gain): the volume slider
stays put and nothing is written to the SD card per step.
"""

from __future__ import annotations

import json
import math
import os
import re
import struct
import subprocess
import threading
import time
import uuid
import wave
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from backend.textsafe import display

MAX_ALARMS = 20
SLEEP_MAX_MIN = 12 * 60
SLEEP_FADE_S = 60
QUIET_DB = -40.0  # where a fade in starts and a fade out ends
LATE_S = 30 * 60  # an alarm missed by less than this (power cut, restart) still rings
RETRY_S = 20  # nothing could play: the speaker may come on
STALL_S = 25  # playing but no progress for this long: the next source
TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
SLEEP_ACTIONS = ("fade", "stop", "shutdown")
SOURCES = ("station", "radio", "file", "file_playlist", "link", "link_playlist", "chime")
RUN_FILE = Path("/run/audio-player/timers.json")
CHIME = Path("/run/audio-player/chime.wav")
SYNCED = Path("/run/systemd/timesync/synchronized")
LOCALTIME = Path("/etc/localtime")


# ---- Clock -------------------------------------------------------------------


def zone_name() -> str:
    """The box's timezone. Read each time: Python caches the one it started with."""
    try:
        target = os.readlink(LOCALTIME)
        name = target.split("zoneinfo/", 1)[1]
        ZoneInfo(name)
        return name
    except (OSError, IndexError, ValueError, ZoneInfoNotFoundError):
        return "UTC"


def set_zone(name: str) -> None:
    if name not in available_timezones():
        raise ValueError(f"unknown timezone: {display(name, 60)}")
    done = subprocess.run(["timedatectl", "set-timezone", name], capture_output=True, text=True, timeout=15, check=False)
    if done.returncode:
        raise ValueError(display(done.stderr, 200) or "could not set the timezone")
    time.tzset()


def clock() -> dict:
    name = zone_name()
    now = datetime.now(ZoneInfo(name))
    return {
        "timezone": name,
        "time": now.strftime("%H:%M"),
        "offset_min": int(now.utcoffset().total_seconds() // 60),
        # A Pi has no clock of its own: until the network has set it, after a
        # power cut it is behind by as long as the power was gone.
        "synchronized": SYNCED.exists(),
    }


def occurrences(alarm: dict, around: float, zone: ZoneInfo, days: range) -> list[float]:
    """When it is due on these days counted from today. A time skipped by the
    change to summer time rings an hour later on the clock, once."""
    hour, minute = map(int, alarm["time"].split(":"))
    today = datetime.fromtimestamp(around, zone).date()
    out = []
    for n in days:
        day = today + timedelta(days=n)
        if not alarm["days"] or day.weekday() in alarm["days"]:
            out.append(datetime(day.year, day.month, day.day, hour, minute, tzinfo=zone).timestamp())
    return out


def next_at(alarm: dict, now: float, zone: ZoneInfo) -> float | None:
    if not alarm["enabled"]:
        return None
    return next((t for t in occurrences(alarm, now, zone, range(0, 9)) if t > now), None)


def due_at(alarm: dict, now: float, zone: ZoneInfo) -> float | None:
    """The time it should be ringing for now, if it hasn't yet."""
    if not alarm["enabled"]:
        return None
    for t in reversed(occurrences(alarm, now, zone, range(-1, 1))):
        if now - LATE_S < t <= now and t > alarm.get("last_fired", 0) and t > alarm.get("changed_at", 0) - 1:
            return t
    return None


# ---- Alarm data --------------------------------------------------------------


def _source(raw: Any, optional: bool = False) -> dict | None:
    if raw is None and optional:
        return None
    if not isinstance(raw, dict) or raw.get("type") not in SOURCES:
        raise ValueError("choose what the alarm plays")
    out: dict = {"type": raw["type"], "name": display(raw.get("name"), 120)}
    if out["type"] == "radio":
        try:
            out["frequency_khz"] = int(raw.get("frequency_khz"))
        except (TypeError, ValueError):
            raise ValueError("choose an FM frequency") from None
        if not 87500 <= out["frequency_khz"] <= 108000:
            raise ValueError("FM goes from 87.5 to 108 MHz")
    elif out["type"] != "chime":
        # A file's id is its path; the player only opens it on a media mount.
        if not isinstance(raw.get("id"), str) or not raw["id"] or len(raw["id"]) > (4096 if out["type"] == "file" else 200):
            raise ValueError("choose what the alarm plays")
        try:
            raw["id"].encode()
        except UnicodeEncodeError:
            raise ValueError("this file's name can't be stored; rename the file") from None
        out["id"] = raw["id"]
    return out


def _number(raw: Any, low: int, high: int, default: int) -> int:
    try:
        return max(low, min(high, int(raw)))
    except (TypeError, ValueError):
        return default


def clean_alarm(raw: dict) -> dict:
    when = str(raw.get("time") or "")
    if not TIME_RE.match(when):
        raise ValueError("the time must look like 07:30")
    days = raw.get("days") or []
    if not isinstance(days, list) or any(d not in range(7) for d in days):
        raise ValueError("days are numbers from 0 (Monday) to 6")
    return {
        "name": display(raw.get("name"), 60),
        "time": when,
        "days": sorted({int(d) for d in days}),  # none: once
        "enabled": bool(raw.get("enabled", True)),
        "source": _source(raw.get("source")),
        "backup": _source(raw.get("backup"), optional=True),
        "volume": _number(raw.get("volume"), 5, 100, 40),
        "ramp_min": _number(raw.get("ramp_min"), 0, 30, 3),
        "stop_after_min": _number(raw.get("stop_after_min"), 5, 240, 60),
        "snooze_min": _number(raw.get("snooze_min"), 1, 30, 10),
    }


def make_chime(path: Path = CHIME) -> Path:
    """Two soft bells and a pause, looped by the player."""
    if path.is_file():
        return path
    rate, frames = 22050, bytearray()
    for i in range(rate * 3):
        t = i / rate
        v = sum(
            math.sin(2 * math.pi * f * (t - at)) * math.exp(-4 * (t - at)) * min(1.0, (t - at) * 200)
            for at, f in ((0.0, 880.0), (0.45, 1108.7))
            if t >= at
        )
        frames += struct.pack("<h", int(max(-1.0, min(1.0, v * 0.5)) * 32767))
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".part")
    with wave.open(str(tmp), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(bytes(frames))
    tmp.replace(path)
    return path


# ---- Service -----------------------------------------------------------------


class Timers:
    """`play(source)` starts one source or raises, `restore(before)` plays what a
    player.snapshot() saw. `player` is PlayerService."""

    def __init__(self, player, state_dir: Path, play: Callable[[dict], None], shut_down: Callable[[], None],
                 restore: Callable[[dict], None], run_file: Path = RUN_FILE,
                 mono: Callable[[], float] = time.monotonic, wall: Callable[[], float] = time.time) -> None:
        self.player, self.play, self.shut_down, self.restore = player, play, shut_down, restore
        self.file = state_dir / "alarms.json"
        self.run_file = run_file
        self.mono, self.wall = mono, wall
        self._lock = threading.RLock()
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._sleep: dict | None = None  # {"ends", "action", "set_at", "fade_from"}, monotonic
        self._ring: dict | None = None
        # After a Try: {"before", "volume", "source"}, what to put back. Done by
        # the worker, and kept until it is done.
        self._back: dict | None = None
        self._alarms = self._read()
        self._restore()

    # Storage

    def _read(self) -> list[dict]:
        try:
            raw = json.loads(self.file.read_text())["alarms"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        out = []
        for a in raw if isinstance(raw, list) else []:
            try:
                out.append({**clean_alarm(a), "id": str(a["id"]), "last_fired": float(a.get("last_fired") or 0),
                            "changed_at": float(a.get("changed_at") or 0)})
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return out

    def _write(self) -> None:
        tmp = self.file.with_suffix(".part")
        with open(tmp, "w") as fh:
            json.dump({"alarms": self._alarms}, fh, indent=1, ensure_ascii=False)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(self.file)

    def _keep(self) -> None:
        """Sleep and ringing survive a backend restart (not a reboot)."""
        try:
            self.run_file.parent.mkdir(parents=True, exist_ok=True)
            self.run_file.write_text(json.dumps({"sleep": self._sleep, "ring": self._ring, "back": self._back}))
        except OSError:
            pass

    def _restore(self) -> None:
        try:
            got = json.loads(self.run_file.read_text())
            self._sleep, self._ring, self._back = got.get("sleep"), got.get("ring"), got.get("back")
        except (OSError, ValueError, AttributeError):
            return
        if self._sleep:
            self._sleep = {"action": "fade", "fade_from": SLEEP_FADE_S, **self._sleep}
        if self._ring:
            self._ring = {"before": None, "since": self._ring.get("played_at", 0.0), "manual": False, **self._ring}
        if self._ring and self._ring["phase"] == "starting":
            self._ring.update(phase="waiting", retry_at=0.0)

    # Alarms, from the UI

    def alarms(self) -> list[dict]:
        now, zone = self.wall(), ZoneInfo(zone_name())
        with self._lock:
            return [{**a, "next_at": next_at(a, now, zone)} for a in self._alarms]

    def save(self, raw: dict, alarm_id: str | None = None) -> dict:
        clean = clean_alarm(raw)
        with self._lock:
            old = next((a for a in self._alarms if a["id"] == alarm_id), None)
            if alarm_id and old is None:
                raise KeyError(alarm_id)
            if old is None and len(self._alarms) >= MAX_ALARMS:
                raise ValueError(f"{MAX_ALARMS} alarms at most")
            # changed_at: an alarm set at 7:10 for 7:00 means tomorrow.
            new = {**clean, "id": alarm_id or uuid.uuid4().hex[:12], "last_fired": (old or {}).get("last_fired", 0),
                   "changed_at": self.wall()}
            if old is None:
                self._alarms.append(new)
            else:
                self._alarms[self._alarms.index(old)] = new
            self._alarms.sort(key=lambda a: a["time"])
            self._write()
            return new

    def delete(self, alarm_id: str) -> bool:
        with self._lock:
            kept = [a for a in self._alarms if a["id"] != alarm_id]
            if len(kept) == len(self._alarms):
                return False
            self._alarms = kept
            self._write()
            return True

    # Sleep timer

    def set_sleep(self, minutes: int, action: str | None = None, allow_shutdown: bool = True) -> None:
        """0 minutes switches it off. No action: the running timer's, or fade.
        allow_shutdown False: the caller may not set or move a shutdown."""
        if action is not None and action not in SLEEP_ACTIONS:
            raise ValueError("the sleep timer can fade, stop or shutdown")
        with self._lock:
            action = action or (self._sleep or {}).get("action", "fade")
            if minutes and action == "shutdown" and not allow_shutdown:
                raise ValueError("shutting the box down is not allowed from here")
            now = self.mono()
            fading = self._sleep is not None and self._sleep["ends"] - now < SLEEP_FADE_S
            minutes = max(0, min(SLEEP_MAX_MIN, int(minutes)))
            self._sleep = (
                {"ends": now + minutes * 60, "action": action, "set_at": now, "fade_from": SLEEP_FADE_S} if minutes else None
            )
            self._keep()
        if fading:
            self.player.set_gain("fade", 0.0)
        self._wake.set()

    # Ringing

    def ring(self, alarm: dict, before: dict | None = None) -> None:
        """before: only trying it out; that state comes back afterwards."""
        with self._lock:
            self._sleep = self._back = None
            now = self.mono()
            self._ring = {
                "alarm": alarm, "before": before, "phase": "waiting", "retry_at": 0.0, "tried": 0,
                "since": now, "manual": False,
                "started": None, "until": now + alarm["stop_after_min"] * 60, "played_at": now, "token": None,
            }
            self._keep()
        self._wake.set()

    def try_alarm(self, alarm_id: str) -> None:
        with self._lock:
            alarm = next((a for a in self._alarms if a["id"] == alarm_id), None)
            # Try pressed again, or while the last one is still being undone:
            # what was there before the first one counts.
            last = self._ring or self._back
        if alarm is None:
            raise KeyError(alarm_id)
        if last is not None and last["before"] is None:
            raise ValueError("an alarm is ringing or snoozed: stop it first")
        if last is None and self.player.recording_active():
            raise ValueError("a recording is running, and trying the alarm would end it")
        before = last["before"] if last else self.player.snapshot()
        with self._lock:
            if last is None and self._sleep:
                before["sleep"] = {"left": self._sleep["ends"] - self.mono(), "action": self._sleep["action"]}
            self.ring(alarm, before)

    def snooze(self) -> bool:
        with self._lock:
            r = self._ring
            if r is None or r["phase"] == "snoozed":
                return False
            again = self.mono() + r["alarm"]["snooze_min"] * 60
            r.update(phase="snoozed", again_at=again, until=again + r["alarm"]["stop_after_min"] * 60)
            self._keep()
        self._halt()
        self.player.set_gain("fade", 0.0)
        return True

    def dismiss(self) -> bool:
        with self._lock:
            if self._ring is None:
                return False
            r, silent = self._ring, self._ring["phase"] == "snoozed"
            self._ring = None
            self._keep()
        chosen = silent and self._progress() is not None
        if not silent:  # while snoozed, something else may be playing
            self._halt()
        self.player.set_gain("fade", 0.0)
        self._undo(r, source=not chosen)
        return True

    def _halt(self) -> None:
        """Stop, also when mpv is too busy to answer the first time. Never
        raises: what comes after it (a shutdown, putting things back) must happen."""
        for _ in range(3):
            try:
                self.player.stop()
                return
            except Exception as exc:  # noqa: BLE001
                print(f"timers: stop: {display(str(exc), 200)}", flush=True)
                self._stop.wait(1)

    def rename_stations(self, ids: dict[str, str]) -> None:
        """Station sync gave stations another id."""
        with self._lock:
            hit = [s for a in self._alarms for s in (a["source"], a.get("backup"))
                   if s and s["type"] == "station" and s["id"] in ids]
            for s in hit:
                s["id"] = ids[s["id"]]
            if hit:
                self._write()

    def _undo(self, r: dict, source: bool) -> None:
        """After a Try, everything as it was. source False: the user chose
        something else meanwhile, so only the volume, unless they set that too."""
        if r["before"] is None:
            return
        with self._lock:
            if self._ring is None:
                self._back = {"before": r["before"], "source": source, "volume": source or not self._by_hand(r)}
                self._keep()
        self._wake.set()

    def _put_back(self) -> None:
        with self._lock:
            back = self._back
        if back is None:
            return
        before = back["before"]
        try:
            if back["volume"]:  # ahead of the music, so nothing starts too loud
                self.player.set_volume(before["volume"], by_hand=False)
            if back["source"]:
                self.player.set_mute(before["muted"])
                self.restore(before)
        except Exception as exc:  # noqa: BLE001 — the timers go on
            print(f"after trying the alarm: {display(str(exc), 200)}", flush=True)
        with self._lock:
            if self._back is not back:
                return  # tried again meanwhile
            self._back = None
            sleep = before.get("sleep")
            if sleep and self._sleep is None:
                now = self.mono()
                self._sleep = {"ends": now + sleep["left"], "action": sleep["action"], "set_at": now, "fade_from": SLEEP_FADE_S}
            self._keep()

    def status(self) -> dict:
        """For the 1 Hz status: cheap."""
        with self._lock:
            now, r, s = self.mono(), self._ring, self._sleep
            wall, zone = self.wall(), ZoneInfo(zone_name())
            coming = min(((t, a) for a in self._alarms if (t := next_at(a, wall, zone))), key=lambda x: x[0], default=None)
            return {
                "sleep_left": max(0, int(s["ends"] - now)) if s else None,
                "sleep_action": s["action"] if s else None,
                "ring": None if r is None else {
                    "name": r["alarm"]["name"],
                    "time": r["alarm"]["time"],
                    "phase": r["phase"],
                    "trial": r["before"] is not None,
                    "again_in": max(0, int(r["again_at"] - now)) if r["phase"] == "snoozed" else None,
                    "snooze_min": r["alarm"]["snooze_min"],
                },
                "next": {"at": int(coming[0]), "time": coming[1]["time"], "name": coming[1]["name"]} if coming else None,
            }

    # Worker

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="timers").start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self._wake.clear()
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — this thread must outlive any failure
                print(f"timers: {type(exc).__name__}: {exc}", flush=True)
            self._wake.wait(0.5 if self._sleep or self._ring else 1.0)  # smooth fades

    def tick(self) -> None:
        self._check_alarms()
        if self._back is not None and self._ring is None:
            self._put_back()
        elif self._ring is not None:
            self._tick_ring()
        elif self._sleep is not None:
            self._tick_sleep()

    def _check_alarms(self) -> None:
        now, zone = self.wall(), ZoneInfo(zone_name())
        with self._lock:
            for a in self._alarms:
                at = due_at(a, now, zone)
                if at is None:
                    continue
                # Written first: a crash while ringing must not ring it again.
                a["last_fired"] = at
                if not a["days"]:
                    a["enabled"] = False
                try:
                    self._write()
                except OSError as exc:  # a full or read-only card must not silence it
                    print(f"alarms: not saved: {exc}", flush=True)
                print(f"alarm {a['time']} {a['name']}".rstrip(), flush=True)
                self.ring(dict(a))
                return

    def _tick_sleep(self) -> None:
        with self._lock:
            s = self._sleep
            if s is None:
                return
            left = s["ends"] - self.mono()
            action = s["action"]
            # A shutdown stays on after Stop: it is about the box, not the music.
            stopped = action != "shutdown" and getattr(self.player, "stopped_at", 0.0) > s["set_at"]
            if left < SLEEP_FADE_S and getattr(self.player, "volume_set_at", 0.0) > s.get("volume_at", s["ends"] - SLEEP_FADE_S):
                # The volume changed during the fade: on from that level, not over it.
                s.update(fade_from=max(1.0, left), volume_at=self.mono())
            if stopped or left <= 0:
                self._sleep = None
                self._keep()
        if stopped:  # Stop pressed: nothing left to fade
            self.player.set_gain("fade", 0.0)
        elif left <= 0:
            self._halt()
            self.player.set_gain("fade", 0.0)
            if action == "shutdown":
                print("sleep timer: shutting down", flush=True)
                self.shut_down()
        elif left < SLEEP_FADE_S and action != "stop":
            self.player.set_gain("fade", QUIET_DB * (1 - min(1.0, left / s["fade_from"])))

    def _tick_ring(self) -> None:
        with self._lock:
            r = self._ring
            if r is None:
                return
            now, phase = self.mono(), r["phase"]
            if phase == "snoozed":
                if now < r["again_at"]:
                    return
                r.update(phase="waiting", retry_at=0.0, tried=0, started=None, played_at=now, since=now, manual=False)
                phase = "waiting"
            # Stop pressed (on the page, the box's button, MQTT): that is the off switch.
            # Something else chosen ends it too, also while it waits for a speaker.
            picked = self._picked(r)
            dismissed = picked or getattr(self.player, "stopped_at", 0.0) > r["played_at"]
            if dismissed:
                self._ring = None
                self._keep()
        if dismissed:
            self.player.set_gain("fade", 0.0)
            self._undo(r, source=not picked)
            return
        if now >= r["until"]:
            self.dismiss()
            return
        if phase == "waiting":
            if now >= r["retry_at"]:
                self._begin(r)
            return
        self._watch(r, now)

    def _sources(self, alarm: dict) -> list[dict]:
        return [s for s in (alarm["source"], alarm.get("backup"), {"type": "chime"}) if s]

    def _begin(self, r: dict) -> None:
        """Starts the first source from r["tried"] on that really plays."""
        r["phase"] = "starting"
        alarm = r["alarm"]
        r["played_at"] = self.mono()
        for n, source in enumerate(self._sources(alarm)):
            if n < r["tried"]:
                continue
            if self._called_off(r):
                break
            try:
                self.player.set_mute(False)
                if not self._by_hand(r):
                    if alarm["ramp_min"] and r["started"] is None:
                        self.player.set_gain("fade", QUIET_DB)
                    self.player.set_volume(alarm["volume"], by_hand=False)
                self.play(source)
                if not self._plays(r):
                    raise RuntimeError("no sound")
            except Exception as exc:  # noqa: BLE001 — whatever it was, try the next one
                print(f"alarm: {source['type']} {source.get('name', '')}: {display(str(exc), 200)}", flush=True)
                continue
            with self._lock:
                if self._called_off(r):
                    break
                now = self.mono()
                r.update(phase="ringing", tried=n, token=self._token(), moved_at=now, position=None)
                if r["started"] is None:
                    r["started"] = now
                self._keep()
            # A speaker that only just took over the slider starts at a safe low
            # level the first time; asked again it goes to the alarm's.
            if not self._by_hand(r):
                self.player.set_volume(alarm["volume"], by_hand=False)
            return
        else:
            with self._lock:
                if self._ring is r and r["phase"] == "starting":
                    # Not even the chime: no output. From the top in a moment.
                    r.update(phase="waiting", tried=0, retry_at=self.mono() + RETRY_S)
                    self._keep()
            return
        # Snoozed or switched off while a source was opening: that one may only
        # have started after the stop. The user's own choice goes on.
        if not self._picked(r):
            self._halt()
        self.player.set_gain("fade", 0.0)
        with self._lock:
            if self._ring is r and r["phase"] == "starting":
                r["phase"] = "waiting"  # the next tick ends it

    def _picked(self, r: dict) -> bool:
        return getattr(self.player, "picked_at", 0.0) > r["played_at"]

    def _called_off(self, r: dict) -> bool:
        return self._ring is not r or r["phase"] != "starting" or self._picked(r) or getattr(self.player, "stopped_at", 0.0) > r["played_at"]

    def _by_hand(self, r: dict) -> bool:
        """The user set the volume since it began: theirs from then on."""
        if not r["manual"] and getattr(self.player, "volume_set_at", 0.0) > r["since"]:
            r["manual"] = True
            self._keep()
        return r["manual"]

    def _idle(self) -> bool:
        mpv = self.player.mpv
        return not mpv.available() or bool(mpv.get_property_safe("idle-active", True))

    def _progress(self) -> float | None:
        if self._idle():
            return None
        pos = self.player.mpv.get_property_safe("time-pos")
        return float(pos) if isinstance(pos, (int, float)) else None

    def _plays(self, r: dict, timeout: float = 20.0) -> bool:
        """Sound is moving, not just opened."""
        end, first = self.mono() + timeout, None
        while self.mono() < end and not self._called_off(r):
            pos = self._progress()
            if pos is not None:
                if first is not None and pos != first:
                    return True
                first = pos if first is None else first
            if self._stop.wait(0.3):
                return False
        return False

    def _token(self) -> list:
        saved = self.player.saved_state()
        meta = saved.get("meta") or {}
        return [saved.get("source"), saved.get("url"), saved.get("path"), saved.get("frequency_khz"), meta.get("playlist_id")]

    def _watch(self, r: dict, now: float) -> None:
        mpv = self.player.mpv
        # At the end of a stream mpv holds its last moment and says "paused".
        ended = mpv.available() and mpv.get_property_safe("eof-reached", False) is True
        paused = not ended and mpv.available() and bool(mpv.get_property_safe("pause", False))
        chosen = r["token"] is not None and self._token() != r["token"]
        if chosen or paused:
            # The user is up and chose something else, or paused it.
            with self._lock:
                if self._ring is not r:
                    return
                self._ring = None
                self._keep()
            self.player.set_gain("fade", 0.0)
            self._undo(r, source=not chosen)
            return
        ramp = r["alarm"]["ramp_min"] * 60
        done = 1.0 if not ramp or self._by_hand(r) else min(1.0, (now - r["started"]) / ramp)
        self.player.set_gain("fade", QUIET_DB * (1 - done))
        pos = self._progress()
        if pos is not None and pos != r.get("position"):
            r.update(position=pos, moved_at=now)
        # Nothing loaded: gone. Otherwise it may be opening a playlist's next link.
        elif now - r.get("moved_at", now) > (4 if ended or self._idle() else STALL_S):
            print("alarm: the sound stopped, trying the next source", flush=True)
            r["tried"] = min(r["tried"] + 1, len(self._sources(r["alarm"])) - 1)
            r.update(phase="waiting", retry_at=0.0)
