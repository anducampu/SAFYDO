"""Scheduled recordings (docs/scheduled-recording.md).

A show on a station, on FM or on a live web link is recorded at its time by an
ffmpeg of its own. Nothing is played and what plays is left alone: a station is
fetched a second time, and FM is read through a shared capture (radio.record_open).

The clock on the wall decides when a recording ends. Whatever interrupts it (the
station drops, the backend or the box restarts) ends one part and starts the
next; the parts are joined at the end. The file then joins the others in the
Recordings panel, in the format chosen for all recordings.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Callable
from zoneinfo import ZoneInfo

from backend.services import guard_proxy, stream_info
from backend.services.recorder import (
    FORMATS, FREE_SPACE_FLOOR, ORPHAN_S, SETTLE_S, Recorder, RecorderError, _plain_file_in, _safe_name, _sidecar, _write_nofollow, file_length,
)
from backend.services.timers import SYNCED, TIME_RE, zone_name
from backend.textsafe import display

MAX_SCHEDULES = 50
MAX_RUNNING = 3  # at once: the network and an SD card are shared with playback
MAX_MINUTES = 12 * 60
MIN_LEFT_S = 30  # less than this left of a show isn't worth starting for
STALL_S = 60  # the file stopped growing: start over
CLOCK_WAIT_S = 180  # after a boot, how long to wait for the time from the internet
SAVE_AGAIN_S = (60, 300, 1800, 7200, 21600)  # a finished recording that could not be saved
STUCK_S = 300  # a drive that takes no writes is tried again after this
BACKOFF_S = (2, 5, 10, 20, 30)
SOURCES = ("station", "radio", "link")
RUN_DIR = Path("/run/audio-player")


def _uptime() -> float:
    try:
        return float(Path("/proc/uptime").read_text().split()[0])
    except (OSError, ValueError, IndexError):
        return CLOCK_WAIT_S


def clock_ready() -> bool:
    """A Pi has no clock of its own: just after a power cut it is behind."""
    return SYNCED.exists() or _uptime() > CLOCK_WAIT_S


def clean(raw: dict) -> dict:
    when = str(raw.get("time") or "")
    if not TIME_RE.match(when):
        raise ValueError("the time must look like 20:00")
    days = raw.get("days") or []
    if not isinstance(days, list) or any(d not in range(7) for d in days):
        raise ValueError("days are numbers from 0 (Monday) to 6")
    day = None
    if not days:
        try:
            day = date.fromisoformat(str(raw.get("date") or "")).isoformat()
        except ValueError:
            raise ValueError("choose a day") from None
    try:
        minutes = int(raw.get("minutes"))
    except (TypeError, ValueError):
        minutes = 0
    if not 1 <= minutes <= MAX_MINUTES:
        raise ValueError("a recording takes from 1 minute to 12 hours")
    src = raw.get("source")
    if not isinstance(src, dict) or src.get("type") not in SOURCES:
        raise ValueError("choose what to record")
    source: dict = {"type": src["type"], "name": display(src.get("name"), 120)}
    if source["type"] == "radio":
        from backend.services.radio import valid_khz

        source["frequency_khz"] = valid_khz(src.get("frequency_khz"))
    else:
        if not isinstance(src.get("id"), str) or not 0 < len(src["id"]) <= 200:
            raise ValueError("choose what to record")
        source["id"] = src["id"]
    return {
        "name": display(raw.get("name"), 60),
        "time": when,
        "days": sorted({int(d) for d in days}),
        "date": day,  # only without days
        "minutes": minutes,
        "enabled": bool(raw.get("enabled", True)),
        "source": source,
    }


def starts(item: dict, now: float, zone: ZoneInfo, days: range) -> list[float]:
    hour, minute = map(int, item["time"].split(":"))
    if item["days"]:
        today = datetime.fromtimestamp(now, zone).date()
        dates = [d for d in (today + timedelta(days=n) for n in days) if d.weekday() in item["days"]]
    else:
        dates = [date.fromisoformat(item["date"])]
    return [datetime(d.year, d.month, d.day, hour, minute, tzinfo=zone).timestamp() for d in dates]


def next_at(item: dict, now: float, zone: ZoneInfo) -> float | None:
    if not item["enabled"]:
        return None
    return next((t for t in starts(item, now, zone, range(0, 9)) if t > now), None)


class _Stop(threading.Event):
    reason = ""


class Schedules:
    def __init__(self, player, radio, state_dir: Path, cfg_get, wall: Callable[[], float] = time.time,
                 ready: Callable[[], bool] = clock_ready, run_dir: Path = RUN_DIR) -> None:
        self.player, self.radio, self._cfg_get = player, radio, cfg_get
        self.recorder: Recorder = player.recorder
        self.file = state_dir / "schedules.json"
        # On the card, not in /run: a recording goes on after a power cut.
        self.runs_file = state_dir / "schedule_runs.json"
        self.wall, self.ready, self.run_dir = wall, ready, run_dir
        self._lock = threading.RLock()
        self._closing = threading.Event()
        self._wake = threading.Event()
        self._items = self._read_items()
        self._runs: list[dict] = self._read_runs()
        self._live: dict[str, dict] = {}  # run id -> {"thread", "stop", "phase", "error", "bytes"}
        self._after: Callable[[], None] | None = None
        self._next: dict | None = None
        self._thread: threading.Thread | None = None

    # ---- storage ----

    def _read_items(self) -> list[dict]:
        try:
            raw = json.loads(self.file.read_text())["schedules"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        out = []
        for x in raw if isinstance(raw, list) else []:
            try:
                out.append({
                    **clean(x), "id": str(x["id"]), "last_fired": float(x.get("last_fired") or 0),
                    "changed_at": float(x.get("changed_at") or 0),
                    "last": x["last"] if isinstance(x.get("last"), dict) else None,
                })
            except (ValueError, KeyError, TypeError, AttributeError):
                continue
        return out

    def _read_runs(self) -> list[dict]:
        try:
            raw = json.loads(self.runs_file.read_text())["runs"]
        except (OSError, ValueError, KeyError, TypeError):
            return []
        need = {"id", "schedule_id", "label", "source", "settings", "started_at", "until", "final", "parts"}
        return [r for r in raw if isinstance(r, dict) and need <= r.keys()] if isinstance(raw, list) else []

    @staticmethod
    def _write(path: Path, data: dict) -> None:
        tmp = path.with_suffix(".part")
        with open(tmp, "w") as fh:
            json.dump(data, fh, indent=1, ensure_ascii=True)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)

    def _keep(self) -> None:
        with self._lock:
            self._write(self.file, {"schedules": self._items})

    def _keep_runs(self) -> None:
        with self._lock:
            try:
                self._write(self.runs_file, {"runs": self._runs})
            except OSError as exc:
                print(f"schedules: {exc}", flush=True)

    # ---- from the UI ----

    def list(self) -> list[dict]:
        now, zone = self.wall(), ZoneInfo(zone_name())
        with self._lock:
            busy = {r["schedule_id"] for r in self._runs if r["id"] in self._live}
            return [{**x, "next_at": next_at(x, now, zone), "recording": x["id"] in busy} for x in self._items]

    def save(self, raw: dict, item_id: str | None = None) -> dict:
        new = clean(raw)
        now, zone = self.wall(), ZoneInfo(zone_name())
        if new["enabled"] and new["date"] and starts(new, now, zone, range(1))[0] + new["minutes"] * 60 - MIN_LEFT_S <= now:
            raise ValueError("that time has already passed")
        with self._lock:
            old = next((x for x in self._items if x["id"] == item_id), None)
            if item_id and old is None:
                raise KeyError(item_id)
            if old is None and len(self._items) >= MAX_SCHEDULES:
                raise ValueError(f"{MAX_SCHEDULES} scheduled recordings at most")
            fired = (old or {}).get("last_fired", 0.0)
            when = ("time", "days", "date", "minutes")
            if old and not any(r["schedule_id"] == item_id for r in self._runs) and (
                    new["date"] or any(new[k] != old[k] for k in when)):
                fired = 0.0  # stopped or over, and set again: also for the show that is on now
            new.update(id=item_id or uuid.uuid4().hex[:12], last_fired=fired,
                       changed_at=now, last=(old or {}).get("last"))
            if old is None:
                self._items.append(new)
            else:
                self._items[self._items.index(old)] = new
            self._items.sort(key=lambda x: x["time"])
            self._keep()
        self._wake.set()
        return new

    def delete(self, item_id: str) -> bool:
        """One that is recording ends first; its file is kept."""
        self.stop_recording(item_id)
        with self._lock:
            kept = [x for x in self._items if x["id"] != item_id]
            if len(kept) == len(self._items):
                return False
            self._items = kept
            self._keep()
        self._wake.set()
        return True

    def stop_recording(self, item_id: str) -> bool:
        with self._lock:
            mine = [self._live[r["id"]] for r in self._runs if r["schedule_id"] == item_id and r["id"] in self._live]
        for live in mine:
            live["stop"].reason = "stopped"
            live["stop"].set()
        return bool(mine)

    def rename_stations(self, ids: dict[str, str]) -> None:
        """Station sync gave stations another id."""
        with self._lock:
            # An item and its run may share one source: each is changed once.
            hit = {id(x["source"]): x["source"] for x in [*self._items, *self._runs]
                   if x["source"]["type"] == "station" and x["source"]["id"] in ids}
            for s in hit.values():
                s["id"] = ids[s["id"]]
            if hit:
                self._keep()
                self._keep_runs()

    def running(self) -> bool:
        with self._lock:
            return bool(self._live)

    def when_done(self, fn: Callable[[], None] | None) -> None:
        """The sleep timer's shutdown waits for the recordings."""
        self._after = fn

    def status(self) -> dict:
        """For every status frame: no disk, no clock maths."""
        now = self.wall()
        with self._lock:
            runs = [
                {"schedule_id": r["schedule_id"], "label": r["label"], "started_at": r["started_at"], "until": r["until"],
                 "elapsed": max(0, round(now - r["started_at"])), "left": max(0, round(r["until"] - now)),
                 **{k: self._live[r["id"]][k] for k in ("phase", "error", "bytes")}}
                for r in self._runs if r["id"] in self._live
            ]
            return {"running": runs, "next": self._next, "shutdown_after": self._after is not None}

    # ---- the clock ----

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._loop, name="schedules", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        """The backend goes down: the parts stay, the next one goes on."""
        self._closing.set()
        self._wake.set()
        with self._lock:
            threads = [x["thread"] for x in self._live.values()]
        for t in threads:
            t.join(8)

    def _loop(self) -> None:
        while not self._closing.is_set():
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 - the next show must still be recorded
                print(f"schedules: {type(exc).__name__}: {exc}", flush=True)
            self._wake.wait(2)
            self._wake.clear()

    def tick(self) -> None:
        if not self.ready():
            return
        now, zone = self.wall(), ZoneInfo(zone_name())
        with self._lock:
            # Cut short by a restart: on with it, or join what is there.
            for run in list(self._runs):
                if run["id"] in self._live or run.get("save_at", 0) > now:
                    continue
                old = now - run["until"] > ORPHAN_S
                if not run.get("waiting") or (not (old and run.get("stuck")) and any(
                        self._there(Path(p["path"]).parent) and os.path.lexists(p["path"]) for p in run["parts"])):
                    self._launch(run)
                elif old:
                    self._runs.remove(run)
                    self._keep_runs()
            changed = False
            for x in self._items:
                if not x["enabled"]:
                    continue
                for t in starts(x, now, zone, range(-1, 1)):
                    end = t + x["minutes"] * 60
                    if t > now or t <= x["last_fired"] or end <= x["changed_at"]:
                        continue
                    if end - now < MIN_LEFT_S:
                        x["last"] = {"at": t, "ok": False, "error": "Missed: the box was off or busy"}
                    elif len(self._live) >= MAX_RUNNING:
                        continue
                    else:
                        self._begin(x, now, end)
                    x["last_fired"] = t
                    if not x["days"]:
                        x["enabled"] = False
                    changed = True
            if changed:
                self._keep()
            nexts = [(at, x) for x in self._items if (at := next_at(x, now, zone)) is not None]
            if nexts:
                at, x = min(nexts, key=lambda n: n[0])
                self._next = {"at": at, "time": x["time"], "name": x["name"] or x["source"]["name"]}
            else:
                self._next = None
            after = None if self._live else self._after
            if after:
                self._after = None
        if after:
            after()

    def _begin(self, item: dict, now: float, until: float) -> None:
        run = {
            "id": uuid.uuid4().hex[:12], "schedule_id": item["id"], "label": item["name"] or item["source"]["name"] or "Recording",
            "source": item["source"], "settings": self._settings(item["source"]), "started_at": now, "until": until,
            "planned": until - now, "final": None, "parts": [],
        }
        self._runs.append(run)
        self._keep_runs()
        self._launch(run)

    def _launch(self, run: dict) -> None:
        stop = _Stop()
        t = threading.Thread(target=self._run, args=(run, stop), name="schedule-rec", daemon=True)
        self._live[run["id"]] = {"thread": t, "stop": stop, "phase": "starting", "error": None, "bytes": 0}
        t.start()

    # ---- one recording ----

    def _settings(self, source: dict) -> dict:
        s = self.recorder.settings()
        # The tuner sends raw PCM: FLAC holds the very same samples in less room.
        s["fm_lossless"] = source["type"] == "radio" and s["format"] == "original"
        return s

    def _set(self, run: dict, **kw) -> None:
        with self._lock:
            if run["id"] in self._live:
                self._live[run["id"]].update(kw)

    def _run(self, run: dict, stop: _Stop) -> None:
        tries, reason, keep = 0, "the end of the show", False
        try:
            while not self._closing.is_set():
                if stop.is_set():
                    reason, run["until"] = stop.reason, min(run["until"], self.wall())
                    break
                if run["until"] - self.wall() <= 1:
                    break
                error, got = "", False
                try:
                    got, end = self._part(run, stop)
                    if end:
                        reason = end
                        break
                    error = "The connection dropped"
                except Exception as exc:  # noqa: BLE001 - every kind is shown and tried again
                    error = display(str(exc), 200) or type(exc).__name__
                if self._closing.is_set() or stop.is_set():
                    continue
                tries = 0 if got else tries + 1
                pause = BACKOFF_S[min(tries, len(BACKOFF_S) - 1)]
                if run["source"]["type"] == "link" and not got:
                    pause = max(pause, 45)  # asking costs seconds of CPU
                self._set(run, phase="retrying", error=error)
                print(f"schedules: {run['label']}: {error}; again in {pause} s", flush=True)
                self._pause(stop, min(pause, max(0.0, run["until"] - self.wall())))
            if self._closing.is_set() and not stop.is_set() and run["until"] - self.wall() > 1:
                keep = True  # the next backend goes on
                return
            run["until"] = min(run["until"], self.wall())  # a restart now only finishes it
            self._keep_runs()
            self._set(run, phase="saving")
            with self._lock:
                error = self._live[run["id"]]["error"]
            try:
                keep = not self._finish(run, reason, error)
            except Exception as exc:  # noqa: BLE001 - what was recorded is still there
                n = run["save_tries"] = run.get("save_tries", 0) + 1
                keep = n <= len(SAVE_AGAIN_S)
                print(f"schedules: {run['label']}: not saved: {type(exc).__name__}: {exc}", flush=True)
                why = f"Could not be saved: {display(str(exc), 200)}. "
                if keep:
                    run["save_at"] = self.wall() + SAVE_AGAIN_S[n - 1]
                self._report(run, {"ok": False, "error": why + (
                    "It is tried again" if keep else "Its .part files are still in the recordings folder")})
        except Exception as exc:  # noqa: BLE001
            print(f"schedules: {run['label']}: {type(exc).__name__}: {exc}", flush=True)
            self._report(run, {"ok": False, "error": display(str(exc), 200)})
        finally:
            with self._lock:
                self._live.pop(run["id"], None)
                if not keep:
                    self._runs.remove(run)
                self._keep_runs()
            self._wake.set()

    def _pause(self, stop: _Stop, seconds: float) -> None:
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0 and not self._closing.is_set() and not stop.wait(min(1.0, left)):
            pass

    def _place(self, run: dict) -> Path:
        """Where the next part goes: beside the others while that drive is there."""
        if run["final"]:
            d = Path(run["final"]).parent
            # A drive with a fault turns read-only and still looks fine.
            if self._there(d) and (d == self.recorder.sd_dir or self.recorder.writable(d)):
                return Path(run["final"])
        out_dir = self.recorder.ready_dir(run["settings"]["location"])
        ext = FORMATS[run["settings"]["format"]][0]
        begun = datetime.fromtimestamp(run["started_at"], ZoneInfo(zone_name()))
        base, n = f"{begun:%Y-%m-%d %H%M} {_safe_name(run['label'])}", 1
        while True:
            final = out_dir / (f"{base}.{ext}" if n == 1 else f"{base} ({n}).{ext}")
            taken = {r["final"] for r in self._runs if r is not run}
            if not os.path.lexists(final) and str(final) not in taken:
                return final
            n += 1

    def _there(self, d: Path) -> bool:
        return self.recorder.holds(d)

    def _part(self, run: dict, stop: _Stop) -> tuple[bool, str]:
        """Record until something ends it. (anything recorded, why it is over for
        good or "" to go on with another part)"""
        source = run["source"]
        ffmpeg = shutil.which("ffmpeg")
        if not ffmpeg:
            raise RecorderError("ffmpeg is not installed")
        inputs, public = self._input(source)  # may take seconds; before the file exists
        with self._lock:
            final = self._place(run)
            if shutil.disk_usage(final.parent).free < FREE_SPACE_FLOOR:
                raise RecorderError("Less than 200 MB free where recordings go")
            part = final.with_name(f"{final.name}.{len(run['parts']) + 1}.part")
            if os.path.lexists(part):
                part.unlink()  # ffmpeg would write through a planted symlink
            run["final"] = str(final)
            entry = {"path": str(part), "started": self.wall()}
            run["parts"].append(entry)
            self._keep_runs()
        s = run["settings"]
        codec = ["-c:a", "flac"] if s.get("fm_lossless") else Recorder._codec_args(s)
        cmd = ["nice", "-n", "10", ffmpeg, "-hide_banner", "-loglevel", "error", "-nostdin", "-y", *inputs,
               "-vn", "-map", "0:a:0", *codec, *self._tags(run),
               # ffmpeg keeps 256 KB back otherwise: over a minute of a small
               # stream, lost in a power cut and taken for a stall.
               "-flush_packets", "1", "-f", FORMATS[s["format"]][1], str(part)]
        # ffmpeg follows redirects and playlists by itself, so each connection is
        # checked. Into the LAN only for a station on the LAN, and once one was
        # seen outside it, never again in this recording.
        run["public"] = bool(run.get("public") or public)
        log = self.run_dir / f"schedule-{run['id']}.log"
        proc: list[subprocess.Popen] = []
        proxy: list[guard_proxy.GuardProxy] = []

        def begin(via: str = "") -> None:
            at = cmd.index("-y") + 1
            full = [*cmd[:at], "-http_proxy", via, *cmd[at:]] if via and "-user_agent" in inputs else cmd
            with open(log, "w") as fh:
                proc.append(subprocess.Popen(full, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=fh))

        def end() -> None:
            if proc and proc[0].poll() is None:
                proc[0].terminate()  # ffmpeg closes the file properly
                try:
                    proc[0].wait(10)
                except subprocess.TimeoutExpired:
                    proc[0].kill()
                    proc[0].wait()

        fm = source["type"] == "radio"
        try:
            if fm:
                self.radio.record_open(source["frequency_khz"], begin)
            else:
                proxy.append(guard_proxy.start_behind_proxy(run["public"], begin))
        except Exception:
            end()
            raise
        try:
            over = self._watch(run, stop, proc[0], part, entry)
        finally:
            if fm:
                self.radio.record_close(end)
            else:
                end()
            if proxy:
                proxy[0].close()
                run["public"] = run["public"] or proxy[0].public_only
            if proc[0].returncode not in (0, 255) and self._live[run["id"]]["bytes"] == 0:
                self._explain(log)
            log.unlink(missing_ok=True)
            if self._there(part.parent) and not os.path.lexists(part):
                run["parts"].remove(entry)  # never made: not to be waited for
        return self._size(part) > 0, over

    def _explain(self, log: Path) -> None:
        try:
            lines = log.read_text(errors="replace").strip().splitlines()
        except OSError:
            lines = []
        # Without the address: a live link's carries a signature.
        text = re.sub(r"https?://\S+", "the stream", lines[-1]) if lines else "nothing arrived"
        raise RecorderError(re.sub(r"^\[[^]]*\]\s*", "", text))

    @staticmethod
    def _size(part: Path) -> int:
        try:
            return part.stat().st_size
        except OSError:
            return 0

    def _watch(self, run: dict, stop: _Stop, proc: subprocess.Popen, part: Path, entry: dict) -> str:
        size, moved = 0, time.monotonic()
        settled = moved
        self._set(run, bytes=0)
        while True:
            if self._closing.is_set():
                return ""
            if stop.wait(1.0):
                return stop.reason
            if run["until"] <= self.wall():
                return "the end of the show"
            now_size = self._size(part)
            if now_size > size:
                if not size:
                    entry["started"] = self.wall() - 1
                size, moved = now_size, time.monotonic()
                done = sum(self._size(Path(p["path"])) for p in run["parts"][:-1])
                self._set(run, phase="recording", error=None, bytes=done + size)
            if time.monotonic() - settled >= SETTLE_S:
                self.recorder.settle_usb(part)
                settled = time.monotonic()
            if proc.poll() is not None or time.monotonic() - moved > STALL_S:
                return ""
            try:
                if shutil.disk_usage(part.parent).free < FREE_SPACE_FLOOR // 2:
                    return "the disk is nearly full"
            except OSError:
                return ""  # the drive went away: the next part finds another place

    def _input(self, source: dict) -> tuple[list[str], bool]:
        """ffmpeg's input options, and whether it may only reach public addresses."""
        if source["type"] == "radio":
            tuner = self.radio.tuner
            return ["-f", "alsa", "-sample_rate", "48000", "-channels", "2",
                    "-c:a", "pcm_s16le" if tuner.pcm_format == "s16le" else "pcm_s32le", "-i", tuner.shared_pcm], True
        # As the player asks: some servers cut a browser off after 32 KB.
        agent, headers = str(self._cfg_get("stream.user_agent") or "") or "libmpv", {}
        if source["type"] == "station":
            station = self.player.get_stream(source["id"])
            if not station:
                raise RecorderError("This station is no longer in the list")
            found = stream_info.record_address(station["url"], agent)
            if not found:
                raise RecorderError("The station didn't answer")
            url, hls, public = found
        else:
            link = self.player.links.get(source["id"])
            if not link:
                raise RecorderError("This link is no longer in the list")
            live = self.player.links.live_stream(link["url"])
            url, hls, public = live["url"], True, True
            headers = {k: v for k, v in live["headers"].items() if isinstance(v, str) and not re.search(r"[\r\n]", k + v)}
            agent = headers.pop("User-Agent", agent)
        out = ["-user_agent", agent, "-rw_timeout", "20000000", "-protocol_whitelist", "http,https,httpproxy,tcp,tls,crypto",
               "-reconnect", "1", "-reconnect_streamed", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "15"]
        if headers:
            out += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
        if not hls:  # an HLS segment ends for real
            out += ["-reconnect_at_eof", "1"]
        return [*out, "-i", url], public

    @staticmethod
    def _tags(run: dict) -> list[str]:
        begun = datetime.fromtimestamp(run["started_at"], ZoneInfo(zone_name()))
        return ["-map_metadata", "-1", "-metadata", f"title={run['label']} — {begun:%Y-%m-%d %H:%M}",
                "-metadata", f"date={begun:%Y-%m-%d}", "-metadata", "encoded_by=SAFYDO"]

    # ---- the file ----

    def _finish(self, run: dict, reason: str, error: str | None) -> bool:
        """Parts into recordings. False: some are on a drive that isn't there now;
        they are finished when it is back."""
        dirs = sorted({Path(p["path"]).parent for p in run["parts"]})
        away = [p for p in run["parts"] if self.recorder.elsewhere(Path(p["path"]))]
        dirs = [d for d in dirs if self._there(d)]
        seconds, saved, stuck = 0.0, [], False
        # One file per drive: one that was pulled mid-show leaves two.
        for d in dirs:
            try:
                for f, took in self._finish_in(run, d, reason):
                    seconds += took
                    saved.append(f.stem)
            except OSError as exc:
                if d == self.recorder.sd_dir:
                    raise
                # Read-only or failing: the other drive's part is saved all the same.
                print(f"schedules: {run['label']}: {exc}", flush=True)
                left = [p for p in run["parts"] if Path(p["path"]).parent == d and p not in away and os.path.lexists(p["path"])]
                away, stuck = away + left, True
                run["save_at"] = self.wall() + STUCK_S
        run["stuck"] = stuck
        if away and not saved:
            error = ("Its drive takes no more files. The file is finished when it does" if stuck
                     else "Its drive isn't there. The file is finished when it is back")
        if saved or not run.get("waiting"):
            self._report(run, {
                "ok": bool(saved), "seconds": round(seconds), "planned": round(run.get("planned") or 0),
                "reason": reason, "error": None if saved else error or "Nothing was recorded",
            })
        run["parts"], run["waiting"] = away, True
        return not away

    def _finish_in(self, run: dict, d: Path, reason: str) -> list[tuple[Path, float]]:
        parts, out = [], []
        for p in run["parts"]:
            f = Path(p["path"])
            if f.parent != d or not _plain_file_in(f, d):
                continue
            if self._size(f) == 0:
                f.unlink(missing_ok=True)
                continue
            parts.append((f, max(0.0, f.stat().st_mtime - p["started"])))
        if not parts:
            return []
        final = Path(run["final"])
        if final.parent != d:
            final = d / re.sub(r"\.\d+\.part$", "", parts[0][0].name)
        for f, took in self._join(run, [p[0] for p in parts], final, [p[1] for p in parts]):
            took = file_length(f) or took  # a server sends some at once at the start
            out.append((f, took))
            about = json.dumps({
                "label": run["label"], "source": run["source"]["type"], "format": run["settings"]["format"],
                "quality": "lossless" if run["settings"].get("fm_lossless") else Recorder._quality_label(run["settings"]),
                "started_at": int(run["started_at"]), "duration": round(took, 1), "ended": reason,
            }, indent=2, ensure_ascii=False)
            try:
                _write_nofollow(_sidecar(f), about)
            except OSError as exc:  # the recording itself is safe
                print(f"schedules: {f.name}: no details stored: {exc}", flush=True)
            self.recorder.settle_usb(f, _sidecar(f), f.parent)
        return out

    def _join(self, run: dict, parts: list[Path], final: Path, took: list[float]) -> list[tuple[Path, float]]:
        def free(want: Path) -> Path:
            n = 2
            out = want
            while os.path.lexists(out):
                out = want.with_name(f"{want.stem} ({n}){want.suffix}")
                n += 1
            return out

        if len(parts) > 1:
            joined = final.with_name(final.name + ".part")
            listing = self.run_dir / f"schedule-{run['id']}.txt"
            # Copied, FLAC would keep the first part's length in its header. Encoded
            # again it is the same samples.
            codec = "flac" if run["settings"]["format"] == "flac" or run["settings"].get("fm_lossless") else "copy"
            quoted = [str(p).replace("'", "'\\''") for p in parts]
            try:
                if os.path.lexists(joined):
                    joined.unlink()
                if shutil.disk_usage(final.parent).free < sum(self._size(p) for p in parts) + FREE_SPACE_FLOOR // 2:
                    raise OSError("no room to join the parts")
                listing.write_text("".join(f"file '{q}'\n" for q in quoted))
                subprocess.run(
                    ["nice", "-n", "10", "ffmpeg", "-hide_banner", "-loglevel", "error", "-nostdin", "-y", "-f", "concat", "-safe", "0",
                     "-i", str(listing), "-map", "0:a:0", "-c:a", codec, *self._tags(run),
                     "-f", FORMATS[run["settings"]["format"]][1], str(joined)],
                    check=True, capture_output=True, timeout=1800)
                if self._size(joined) < sum(self._size(p) for p in parts) * 0.9:
                    raise OSError("the joined file is too short")
                out = free(final)
                os.replace(joined, out)
                for p in parts:
                    p.unlink(missing_ok=True)
                return [(out, sum(took))]
            except (OSError, subprocess.SubprocessError) as exc:
                print(f"schedules: {run['label']}: parts kept apart: {exc}", flush=True)
                joined.unlink(missing_ok=True)
            finally:
                listing.unlink(missing_ok=True)
        out = []
        for p, seconds in zip(parts, took):
            target = free(final)
            os.replace(p, target)
            out.append((target, seconds))
        return out

    def _report(self, run: dict, last: dict) -> None:
        with self._lock:
            for x in self._items:
                if x["id"] == run["schedule_id"]:
                    x["last"] = {"at": run["started_at"], **last}
                    try:
                        self._keep()
                    except OSError as exc:
                        print(f"schedules: {exc}", flush=True)
