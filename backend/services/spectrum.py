"""Stereo VU tap — one astats branch inside mpv's af chain.

The audio path stays single-ao (a second ALSA output broke bluealsa); the tap
is an asplit side branch measured with astats (per-channel RMS) and written by
ametadata to two tmpfs logs (left / right). This replaces the old 5-band
spectrum tap with a lighter, faster stereo level meter — one measurement pass
instead of five bandpass branches.

The graph keeps the "viztap" label so player._viz_filters_present() still
recognises an attached tap and does not try to re-add it.
"""

from __future__ import annotations

import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from backend.services.mpv import MpvClient

VIZ_DIR = Path("/run/audio-player")
LEFT_LOG = VIZ_DIR / "viz_left.log"
RIGHT_LOG = VIZ_DIR / "viz_right.log"
CHANNEL_LOGS = (LEFT_LOG, RIGHT_LOG)

# Optional 5-band branch (the 5x5 matrix's "bands" layout), only in the graph
# while something asks for it: mono, at the tap's 24 kHz, five bandpass + astats pairs, one
# log each. Centre frequencies ~1.6 octaves apart, Q 1.4 (neighbours ~12 dB
# down, measured with tones).
BAND_FREQS = (80, 250, 800, 2500, 6000)
BAND_LOGS = tuple(VIZ_DIR / f"viz_band{i}.log" for i in range(len(BAND_FREQS)))
# Per-band auto-gain: treble carries far less energy than bass, so on one fixed
# scale the top bands would barely move. Each band shows a BAND_WINDOW_DB window
# under its own ceiling, which follows peaks at once and sinks slowly.
BAND_WINDOW_DB = 24.0
BAND_CEIL_FALL_DB_S = 3.0
BAND_CEIL_MIN_DB = -48.0   # never stretch a quiet band up into its noise
BAND_GATE_DB = -70.0       # below this a band is dark
BAND_GAMMA = 1.6
ALL_LOGS = CHANNEL_LOGS + BAND_LOGS
RMS_RE = re.compile(r"RMS_level=(-?[\d.]+)")

# Tap runs at 24 kHz; 1200 samples = one 50 ms stats frame (20 fps).
TAP_RATE = 24000
TAP_FRAME = 1200

# VU scale: unlike the old per-band auto-gain spectrum, a VU meter shows real
# level — quiet is short, loud is tall — so map a fixed RMS window to the bar.
FLOOR_DB = -50.0
SPAN_DB = 0.0 - FLOOR_DB

TAIL_BYTES = 2048
# ametadata appends forever (~1.5 kB/s per channel); sparse-truncate now and
# then so tmpfs pages free while mpv keeps writing at its own offset. Measured
# as bytes written *since the last rotation*, never as raw st_size — see
# _read_last_rms for why that distinction is the whole ballgame.
ROTATE_BYTES = 4 * 1024 * 1024

# Fast meter: near-instant attack, quick release so the line tracks transients.
ATTACK = 0.9
RELEASE = 0.28
DECAY = 0.82

# The tap sits in mpv's filter chain, which runs ~one output buffer *ahead* of
# what the speaker plays: mpv --audio-buffer=0.5 s + BlueALSA/A2DP + speaker
# buffer (~0.15 s). So the measured level leads the sound by ~0.65 s. We hold a
# short history and emit the level from OUTPUT_DELAY_S ago, so the bars line up
# with what's actually heard. Env-tunable if a speaker's latency differs.
OUTPUT_DELAY_S = float(os.environ.get("VU_DELAY_S", "0.65"))
# Cover the delay plus slack at the ~20 Hz tick rate.
HISTORY_LEN = max(16, round((OUTPUT_DELAY_S + 2.0) * 25))


class SpectrumTap:
    """Reads per-channel astats logs; exposes normalized 0..1 [left, right]."""

    def __init__(self, mpv: MpvClient | None = None) -> None:
        self._mpv = mpv
        self._smooth = [0.0, 0.0]
        n = len(ALL_LOGS)
        self._last_size = [0] * n
        self._stale_ticks = [0] * n
        # Apparent size each log was last sparse-truncated at; bytes written
        # past it is what actually occupies tmpfs.
        self._rotate_base = [0] * n
        # 5-band branch: wanted by a consumer, and whether the graph last built
        # has it (a difference means the filters must be rebuilt).
        self.bands_wanted = False
        self.bands_built = False
        self._band_smooth = [0.0] * len(BAND_FREQS)
        self._band_ceil = [BAND_CEIL_MIN_DB] * len(BAND_FREQS)
        self._band_at = 0.0
        self._band_history: deque[tuple[float, list[float]]] = deque(maxlen=HISTORY_LEN)
        self._attached = False
        self._lock = threading.Lock()
        # (monotonic_ts, [L, R]) samples, for the output-latency delay.
        self._history: deque[tuple[float, list[float]]] = deque(maxlen=HISTORY_LEN)

    # Filters ahead of the split, for a source that needs them. See RAW_PCM_GROUP
    # in backend.services.radio.
    pre_filter = ""

    def bind_mpv(self, mpv: MpvClient) -> None:
        self._mpv = mpv

    def filter_specs(self) -> list[str]:
        # astats sets lavfi.astats.<ch>.RMS_level per channel each frame; two
        # ametadata prints fan channel 1/2 out to their own tmpfs logs. A mono
        # source only sets channel 1, so the right log stays empty → mirrored.
        graph = (
            f"{self.pre_filter}asplit=2[vizmain][viztap];"
            f"[viztap]aresample={TAP_RATE},asetnsamples=n={TAP_FRAME},"
            "astats=metadata=1:reset=1:measure_overall=none:measure_perchannel=RMS_level,"
            f"ametadata=mode=print:key=lavfi.astats.1.RMS_level:file={LEFT_LOG}:direct=1,"
            f"ametadata=mode=print:key=lavfi.astats.2.RMS_level:file={RIGHT_LOG}:direct=1,"
            "anullsink;"
            "[vizmain]anull"
        )
        self.bands_built = self.bands_wanted
        if self.bands_wanted:
            # Split after the stereo tap's own resample (one resampler for both;
            # a second one from the source rate cost mpv ~9 % of a core on the
            # 3 A+). "vizbands" marks a graph that has the bands.
            tap = f"[viztap]aresample={TAP_RATE},"
            graph = graph.replace(tap, f"{tap}asplit=2[vizvu][vizbands];[vizvu]", 1)
            outs = "".join(f"[vb{i}]" for i in range(len(BAND_FREQS)))
            bands = (
                f"[vizbands]aformat=channel_layouts=mono,"
                f"asetnsamples=n={TAP_FRAME},asplit={len(BAND_FREQS)}{outs};"
            )
            for i, (freq, log) in enumerate(zip(BAND_FREQS, BAND_LOGS)):
                bands += (
                    f"[vb{i}]bandpass=f={freq}:width_type=q:width=1.4,"
                    "astats=metadata=1:reset=1:measure_overall=none:measure_perchannel=RMS_level,"
                    f"ametadata=mode=print:key=lavfi.astats.1.RMS_level:file={log}:direct=1,"
                    "anullsink;"
                )
            graph = graph.replace("[vizmain]anull", bands + "[vizmain]anull", 1)
        return [f"lavfi=[{graph}]"]

    def prepare_log(self) -> None:
        """Truncate channel logs before mpv (re)opens ametadata — never after attach."""
        try:
            VIZ_DIR.mkdir(parents=True, exist_ok=True)
            for log in CHANNEL_LOGS + (BAND_LOGS if self.bands_wanted else ()):
                log.write_text("")
        except OSError:
            pass
        with self._lock:
            # A fresh ametadata opens the log O_TRUNC, so its write offset is
            # back at zero and so is our rotation baseline.
            n = len(ALL_LOGS)
            self._rotate_base = [0] * n
            self._last_size = [0] * n
            self._stale_ticks = [0] * n

    def set_attached(self, attached: bool) -> None:
        self._attached = attached

    def tick(self, *, analyze: bool) -> list[float]:
        with self._lock:
            if analyze:
                dbs = [self._read_last_rms(i, log) for i, log in enumerate(CHANNEL_LOGS)]
                # Mono source: only channel 1 is measured — mirror L onto R.
                if dbs[1] is None and dbs[0] is not None:
                    dbs[1] = dbs[0]
                for i, db in enumerate(dbs):
                    if db is None:
                        self._smooth[i] *= DECAY
                        continue
                    db = max(-90.0, min(0.0, db))
                    target = max(0.0, min(1.0, (db - FLOOR_DB) / SPAN_DB))
                    alpha = ATTACK if target > self._smooth[i] else RELEASE
                    self._smooth[i] += (target - self._smooth[i]) * alpha
            else:
                self._decay_all()

            now = time.monotonic()
            self._history.append((now, list(self._smooth)))
            if self.bands_wanted and self.bands_built:
                self._tick_bands(now, analyze)
            return self._delayed(now)

    def _tick_bands(self, now: float, analyze: bool) -> None:
        dt = max(0.0, min(0.5, now - self._band_at)) if self._band_at else 0.05
        self._band_at = now
        off = len(CHANNEL_LOGS)
        for b in range(len(BAND_FREQS)):
            db = self._read_last_rms(off + b, BAND_LOGS[b]) if analyze else None
            if db is None or db < BAND_GATE_DB:
                self._band_smooth[b] *= DECAY
                continue
            ceil = max(db, self._band_ceil[b] - BAND_CEIL_FALL_DB_S * dt, BAND_CEIL_MIN_DB)
            self._band_ceil[b] = ceil
            target = max(0.0, min(1.0, (db - (ceil - BAND_WINDOW_DB)) / BAND_WINDOW_DB)) ** BAND_GAMMA
            alpha = ATTACK if target > self._band_smooth[b] else RELEASE
            self._band_smooth[b] += (target - self._band_smooth[b]) * alpha
        self._band_history.append((now, list(self._band_smooth)))

    def bands(self) -> list[float]:
        """The five band levels (0..1) from OUTPUT_DELAY_S ago; zeros while
        the branch is not in the graph."""
        with self._lock:
            if not (self.bands_wanted and self.bands_built) or not self._band_history:
                return [0.0] * len(BAND_FREQS)
            cutoff = time.monotonic() - OUTPUT_DELAY_S
            chosen = self._band_history[0][1]
            for ts, val in self._band_history:
                if ts <= cutoff:
                    chosen = val
                else:
                    break
            return [round(v, 4) for v in chosen]

    def levels(self) -> list[float]:
        with self._lock:
            return self._delayed()

    def _delayed(self, now: float | None = None) -> list[float]:
        """The level from OUTPUT_DELAY_S ago — aligned with what's heard."""
        if not self._history:
            return self._out()
        cutoff = (now if now is not None else time.monotonic()) - OUTPUT_DELAY_S
        chosen = self._history[0][1]
        for ts, val in self._history:
            if ts <= cutoff:
                chosen = val
            else:
                break
        return [round(v, 4) for v in chosen]

    def _out(self) -> list[float]:
        return [round(v, 4) for v in self._smooth]

    def _read_last_rms(self, i: int, log: Path) -> float | None:
        try:
            size = log.stat().st_size
            if size < self._rotate_base[i]:
                # Smaller than where we last rotated: mpv reopened the log, so
                # its write offset — and our baseline — are back at zero.
                self._rotate_base[i] = 0
            if size < 16:
                return None
            if size - self._rotate_base[i] > ROTATE_BYTES:
                # Sparse-truncate frees the tmpfs pages, but mpv holds the log
                # open at its own offset: the next write lands back out at ~size
                # over a hole, so st_size never comes down. Hence the baseline
                # moves with it. Comparing raw st_size instead re-truncated on
                # every tick from here on and never returned a level again —
                # both VU meters died ~45 min into a stream and only came back
                # when the filter chain was rebuilt (play/change stream).
                os.truncate(log, 0)
                self._rotate_base[i] = size
                self._last_size[i] = 0
                self._stale_ticks[i] = 0
                return None
            # Freshness: when playback stalls mpv stops writing, so the last
            # value would pin the meter forever. Tolerate a few static reads.
            if size == self._last_size[i]:
                self._stale_ticks[i] += 1
                if self._stale_ticks[i] > 6:
                    return None
            else:
                self._last_size[i] = size
                self._stale_ticks[i] = 0
            with log.open("r", errors="replace") as fh:
                fh.seek(max(0, size - TAIL_BYTES))
                chunk = fh.read()
        except OSError:
            return None
        values = RMS_RE.findall(chunk)
        if not values:
            return None  # silence prints -inf, which the regex skips
        return float(values[-1])

    def _decay_all(self) -> None:
        for i in range(len(self._smooth)):
            self._smooth[i] *= DECAY
