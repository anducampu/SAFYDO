"""Equal loudness between stations.

Each station is measured once in the background (EBU R128, ffmpeg's ebur128, on
about a minute of audio) and gets one fixed gain while it plays. Nothing is
compressed or limited: the music's own dynamics stay as they were sent.

- A gain up never goes past the station's own peaks, so it can't clip. A quiet
  station with loud peaks (speech, classical) therefore stays a little quieter.
- Whatever isn't measured (a new station, files, links, FM, live inputs) gets the
  gain of the typical station, so changing to it is no jump either.
- Three samples, hours apart, are averaged: one can fall on the news or an ad.

The gain is PlayerService.set_gain("loudness"), a stage apart from the volume.
Measurements are kept per address, in the state folder, written rarely.
"""

from __future__ import annotations

import json
import os
import re
import statistics
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from backend.services import station_lookup, stream_info
from backend.textsafe import display

# LUFS. Lower: more room to raise the quiet ones, so more even, and all of it quieter.
TARGETS = {"loud": -14.0, "balanced": -18.0, "even": -23.0}
DEFAULT_TARGET = "balanced"
TYPICAL = -11.5  # until enough stations are measured (median of the first 24 here)
MAX_UP, MAX_DOWN = 12.0, 24.0  # mpv's own limit is +12 dB
PEAK_MARGIN = 1.0

SAMPLES = 3
SAMPLE_GAP_S = 4 * 3600
SAMPLE_SECONDS = 50.0
SAMPLE_BYTES = 6 * 1024 * 1024
MIN_SECONDS = 15.0  # less is a jingle
AT_ONCE = 3  # downloads; the decoding is one at a time
RETRY_S = 6 * 3600
SAVE_EVERY_S = 300
MEMORY = 512 * 1024 * 1024


def measure(audio: bytes) -> tuple[float, float, float] | None:
    """(LUFS, sample peak dBFS, seconds) of encoded audio. Mono counts as one
    channel, like mpv plays it: 3 dB down on each of the two speakers."""
    cmd = [
        "prlimit", f"--as={MEMORY}", "nice", "-n", "15", "ffmpeg", "-hide_banner", "-nostdin", "-threads", "1",
        # pipe only: a crafted playlist in the data must not make it open anything.
        "-protocol_whitelist", "pipe", "-t", "180", "-i", "pipe:0", "-map", "0:a:0",
        "-af", "ebur128=peak=sample:framelog=quiet", "-f", "null", "-",
    ]
    try:
        run = subprocess.run(cmd, input=audio, capture_output=True, timeout=90, check=False)
    except (OSError, subprocess.SubprocessError):
        return None
    return parse(run.stderr.decode("utf-8", "replace"))


def parse(text: str) -> tuple[float, float, float] | None:
    loud = re.findall(r"^\s+I:\s+(-?[\d.]+) LUFS", text, re.M)
    peak = re.findall(r"^\s+Peak:\s+(-?[\d.]+) dBFS", text, re.M)
    length = re.findall(r"time=(\d+):(\d+):([\d.]+)", text)
    if not (loud and peak and length):
        return None
    h, m, s = length[-1]
    lufs, seconds = float(loud[-1]), int(h) * 3600 + int(m) * 60 + float(s)
    # -70 is the meter's floor: silence. Nothing real is under -50.
    return (lufs, float(peak[-1]), seconds) if -50 <= lufs <= 10 and seconds >= MIN_SECONDS else None


def gain_db(target: float, lufs: float, peak: float | None) -> float:
    gain = target - lufs
    if gain > 0:
        gain = 0.0 if peak is None else max(0.0, min(gain, -PEAK_MARGIN - peak))
    return round(max(-MAX_DOWN, min(MAX_UP, gain)), 1)


class Loudness:
    def __init__(self, player, state_dir: Path, cfg_get, cfg_set, fetch=None, meter=measure, wall=time.time) -> None:
        self.player, self._cfg_get, self._cfg_set = player, cfg_get, cfg_set
        self.file = state_dir / "loudness.json"
        self._fetch, self._meter, self._wall = fetch or self._sample, meter, wall
        self._lock = threading.RLock()
        self._wake, self._stop = threading.Event(), threading.Event()
        self._failed: dict[str, float] = {}  # url -> when to try again
        self._now: list[str] = []  # names being measured
        self._dirty_since: float | None = None
        self._data = self._read()

    # Settings

    def enabled(self) -> bool:
        return str(self._cfg_get("loudness.enabled")).lower() == "true"

    def target_name(self) -> str:
        name = str(self._cfg_get("loudness.target") or "")
        return name if name in TARGETS else DEFAULT_TARGET

    def configure(self, enabled: bool | None = None, target: str | None = None) -> None:
        if target is not None:
            if target not in TARGETS:
                raise ValueError(f"unknown level: {display(target, 20)}")
            self._cfg_set("loudness.target", target)
        if enabled is not None:
            self._cfg_set("loudness.enabled", "true" if enabled else "false")
        self.apply()
        self._wake.set()

    # Storage: {url: {"lufs": [...], "peak": x, "at": seconds}}

    def _read(self) -> dict[str, dict]:
        try:
            raw = json.loads(self.file.read_text())["stations"]
            return {
                str(u): {"lufs": [float(x) for x in m["lufs"]][-SAMPLES:], "peak": float(m["peak"]), "at": float(m["at"])}
                for u, m in raw.items() if m["lufs"]
            }
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return {}

    def _save(self, force: bool = False) -> None:
        with self._lock:
            since = self._dirty_since
            if since is None or (not force and 0 <= self._wall() - since < SAVE_EVERY_S):
                return
            known = {s.get("url") for s in self.player.list_streams(include_disabled=True)}
            self._data = {u: m for u, m in self._data.items() if u in known}
            tmp = self.file.with_suffix(".part")
            try:
                with open(tmp, "w") as fh:
                    json.dump({"stations": self._data}, fh, indent=1, ensure_ascii=True)
                    fh.flush()
                    os.fsync(fh.fileno())
                tmp.replace(self.file)
                self._dirty_since = None
            except OSError as exc:
                print(f"loudness: {exc}", flush=True)

    # Gain

    def typical(self) -> float:
        with self._lock:
            all_ = [statistics.fmean(m["lufs"]) for m in self._data.values()]
        return statistics.median(all_) if len(all_) >= 5 else TYPICAL

    def gain_for(self, url: str | None) -> float:
        """dB for this source; not a measured station: the typical one's."""
        if not self.enabled():
            return 0.0
        target = TARGETS[self.target_name()]
        with self._lock:
            m = self._data.get(url) if url else None
            if m:
                return gain_db(target, statistics.fmean(m["lufs"]), m["peak"])
        return gain_db(target, self.typical(), None)

    def on_source(self, target: str | None) -> None:
        """mpv is about to open this."""
        self.player.set_gain("loudness", self.gain_for(target))

    def apply(self) -> None:
        """To what plays now (the setting changed, or mpv is a new one)."""
        mpv = self.player.mpv
        self.on_source(mpv.get_property_safe("path") if mpv.available() else None)

    # Measuring

    def _sample(self, url: str) -> bytes | None:
        # As the player asks: some servers cut a browser off after 32 KB.
        agent = str(self._cfg_get("stream.user_agent") or "") or "libmpv"
        return stream_info.audio_sample(url, SAMPLE_SECONDS, SAMPLE_BYTES, agent)

    def _todo(self) -> list[dict]:
        """Never measured first (what plays now ahead of all), then the ones
        due for another sample."""
        now, playing = self._wall(), None
        if self.player.mpv.available():
            playing = self.player.mpv.get_property_safe("path")
        new, more, seen = [], [], set()
        with self._lock:
            for s in self.player.list_streams():
                url = s.get("url")
                if not url or url in seen or self._failed.get(url, 0) > now:
                    continue
                seen.add(url)
                m = self._data.get(url)
                if m is None:
                    new.append(s)
                elif len(m["lufs"]) < SAMPLES and not 0 <= now - m["at"] < SAMPLE_GAP_S:
                    more.append(s)
        new.sort(key=lambda s: s["url"] != playing)
        return new or more

    def _busy(self) -> bool:
        """The connection has enough to do: what plays is waiting for data."""
        return self.player.mpv.available() and bool(self.player.mpv.get_property_safe("paused-for-cache", False))

    def step(self) -> bool:
        """Measures up to AT_ONCE stations. False: nothing to do."""
        batch = self._todo()[:AT_ONCE]
        if not batch:
            self._save(force=True)
            return False
        self._now = [display(s.get("name"), 80) for s in batch]
        try:
            with ThreadPoolExecutor(AT_ONCE) as pool:
                samples = list(pool.map(lambda s: self._try_fetch(s["url"]), batch))
            for i, s in enumerate(batch):
                audio, samples[i] = samples[i], None  # megabytes: let go at once
                self._store(s["url"], self._meter(audio) if audio else None)
        finally:
            self._now = []
            station_lookup.release_memory()
        self._save()
        return True

    def _try_fetch(self, url: str) -> bytes | None:
        try:
            return self._fetch(url)
        except Exception:  # noqa: BLE001 — odd data from a server must not stop the rest
            return None

    def _store(self, url: str, got: tuple[float, float, float] | None) -> None:
        with self._lock:
            if got is None:
                self._failed[url] = self._wall() + RETRY_S
                return
            self._failed.pop(url, None)
            m = self._data.get(url) or {"lufs": [], "peak": -99.0}
            self._data[url] = {
                "lufs": [*m["lufs"], round(got[0], 1)][-SAMPLES:], "peak": round(max(m["peak"], got[1]), 1),
                "at": round(self._wall()),
            }
            if self._dirty_since is None:
                self._dirty_since = self._wall()

    def measure_again(self, stream_id: str | None = None) -> None:
        """Forgets one station's measurement, or all of them."""
        with self._lock:
            if stream_id is None:
                self._data, self._failed = {}, {}
            else:
                stream = self.player.get_stream(stream_id)
                if stream is None:
                    raise KeyError(stream_id)
                self._data.pop(stream["url"], None)
                self._failed.pop(stream["url"], None)
            self._dirty_since = self._dirty_since or self._wall()
        self._wake.set()

    def start(self) -> None:
        threading.Thread(target=self._loop, daemon=True, name="loudness").start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()
        self._save(force=True)  # what was measured since the last save

    def _loop(self) -> None:
        try:
            self.apply()  # a station that kept playing through a backend restart
        except Exception as exc:  # noqa: BLE001 — a busy mpv: the next station gets its gain
            print(f"loudness: {type(exc).__name__}: {display(str(exc), 200)}", flush=True)
        self._wake.wait(30)  # the box has better things to do while it starts
        while not self._stop.is_set():
            self._wake.clear()
            pause = 60.0
            try:
                if self.enabled() and not self._busy() and self.step():
                    pause = 1.0
            except Exception as exc:  # noqa: BLE001 — this thread must outlive any failure
                print(f"loudness: {type(exc).__name__}: {display(str(exc), 200)}", flush=True)
            self._wake.wait(pause)

    def status(self) -> dict:
        streams, now = self.player.list_streams(), self._wall()
        target = TARGETS[self.target_name()]
        with self._lock:
            rows = []
            for s in streams:
                m = self._data.get(s.get("url"))
                lufs = statistics.fmean(m["lufs"]) if m else None
                rows.append({
                    "id": s.get("id"),
                    "name": display(s.get("name"), 120),
                    "lufs": None if lufs is None else round(lufs, 1),
                    "gain": gain_db(target, lufs, m["peak"]) if m else None,
                    # What its peaks keep it under the others by.
                    "short": round(max(0.0, target - lufs - gain_db(target, lufs, m["peak"])), 1) if m else None,
                    "failed": self._failed.get(s.get("url"), 0) > now,
                })
        return {
            "enabled": self.enabled(),
            "target": self.target_name(),
            "targets": TARGETS,
            "stations": rows,
            "measuring": list(self._now),
            "typical_gain": gain_db(target, self.typical(), None),
            "playing_gain": self.player.gain("loudness"),
        }
