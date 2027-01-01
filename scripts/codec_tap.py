#!/usr/bin/python3 -I
"""Copy of the audio for the wired cards (docs/codec-zero.md, docs/usb-audio.md).

All outputs at once: mpv keeps one audio output, the Bluetooth speaker through
ALSA's safydo_multi, or without one the loopback card through safydo_wired
(config/alsa/51-safydo-multi.conf). That `file` plugin starts this through popen
each time mpv opens its output, and writes everything mpv plays to our stdin as
a WAV stream, while the same audio goes on to the speaker. We play it to each
card in SINKS_FILE (Codec Zero, USB sound card, the FM transmitter's tap), late
by the delay that keeps them in step. The list is read again every second: a
card switched on, off, plugged in or pulled out needs no new output. Every card
has its own Relay, since each runs on its own clock.

Timing. A frame reaches us when mpv hands it to the Bluetooth output, which
holds about audio.output_buffer (0.5 s) ahead of the radio, and the speaker
adds its own decode delay. So the wired copy has to sound TARGET after it
arrives, TARGET = output buffer + the speaker's delay, about 0.65 s (the
backend writes it to TARGET_FILE; the UI's "Wired delay"). We measure our
latency as what we hold plus what the codec's own buffer holds
(snd_pcm_delay), and keep its median over WINDOW_S at TARGET.

Drift. The Bluetooth side runs on the Pi's clock, the codec on its own, so the
latency creeps (about 50 ppm, 3 ms a minute). A small error is taken out by
dropping or repeating one frame at a time, spread over the next window (at
most one in MIN_STEP frames, 0.5 %); a big one (a new target, a long
Bluetooth stall) by one jump. Bursts are normal: mpv fills its buffer at the
start, and every Bluetooth stall (0.5-0.9 s) stops the writes to us too,
followed by a catch-up burst. The median over a window looks through them.

This must never hold the speaker up: the plugin's writes to us block, so stdin
is read at once, always. If the codec cannot be opened we still read and
discard, so the speaker plays on.

The cards are opened with libasound through ctypes (no Python ALSA binding on
the board), at the rate and format that arrive: float from the plug in front
(--float, since the WAV header cannot say so).
"""

from __future__ import annotations

import ctypes
import json
import os
import select
import struct
import sys
import time
from collections import deque
from pathlib import Path

RUN = "/run/audio-player"
TARGET_FILE = f"{RUN}/codec_tap.target"  # milliseconds, written by the backend
HDMI_TARGET_FILE = f"{RUN}/codec_tap.hdmi_target"  # the same for an HDMI screen
STATUS_FILE = f"{RUN}/codec_tap.json"
SINKS_FILE = f"{RUN}/tap_sinks"  # ALSA names, one a line (backend/services/wired.py)
FMTX_SINK = "plug:safydo_fmtx_alone"  # 1 s late by design: never in step with the cards
REOPEN_S = 3.0  # between tries at a card that would not open, or went away
DEFAULT_TARGET_MS = 0  # as soon as it can
DEVICE_BUFFER_US = 30_000  # the codec's own ALSA buffer
# HDMI (snd_bcm2835) goes silent for a moment, without an underrun, whenever a
# buffer this small is not full: about 4 ms a second. Only the buffer is bigger:
# more of what we hold sits in the card, the latency stays the same.
HDMI_BUFFER_US = 100_000
# The lowest latency that never runs dry: the usual (90th percentile) arrival in LUMP_S (we
# get mpv's writes in lumps, ~125 ms), the device buffer, a margin, and a
# little more for each recent underrun.
LUMP_S = 30.0
FLOOR_MARGIN_MS = 15.0
UNDERRUN_PAD_MS = 15.0
UNDERRUN_MEMORY_S = 120.0
FIRST_LUMP_MS = 130.0  # until the first arrivals are seen
WINDOW_S = 10.0
DEAD_MS = 8.0  # inside this, leave it alone: the arrivals are no steadier
JUMP_MS = 120.0  # past this, one jump instead of a slow correction
# Between two cards the difference in latency is exact at any moment (the lumps
# cancel out), so one card leads and the others are held against it.
FOLLOW_WINDOW_S = 4.0
FOLLOW_DEAD_MS = 1.0
FOLLOW_JUMP_MS = 20.0
MIN_STEP = 200  # at most one dropped or repeated frame in this many
POLL_S = 0.01
STATUS_EVERY = 1.0
# A playing card takes data every few ms. One that takes nothing for this long
# hangs without reporting an error, while what we hold for it grows without end.
STUCK_S = 3.0

SND_PCM_STREAM_PLAYBACK = 0
SND_PCM_NONBLOCK = 1
SND_PCM_ACCESS_RW_INTERLEAVED = 3
SND_PCM_FORMAT = {(16, 2): 2, (24, 4): 8, (32, 4): 10}  # S16_LE, S24_LE, S32_LE
SND_PCM_FORMAT_FLOAT_LE = 14
EAGAIN, EPIPE, ESTRPIPE = 11, 32, 86


def log(msg: str) -> None:
    print(f"codec_tap: {msg}", file=sys.stderr, flush=True)


def read_exact(fd: int, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = os.read(fd, n - len(out))
        if not chunk:
            break
        out += chunk
    return out


def parse_header(fd: int) -> tuple[int, int, int, int]:
    """(rate, channels, bits, bytes per sample) from the RIFF header; leaves fd
    at the data. Same reader as fmtx_tap.py."""
    head = read_exact(fd, 12)
    if len(head) < 12 or head[:4] != b"RIFF" or head[8:12] != b"WAVE":
        raise ValueError("no WAV header")
    rate = channels = bits = align = 0
    while True:
        ck = read_exact(fd, 8)
        if len(ck) < 8:
            raise ValueError("truncated header")
        cid, size = ck[:4], struct.unpack("<I", ck[4:])[0]
        if cid == b"data":
            break
        body = read_exact(fd, size + (size & 1))
        if cid == b"fmt " and len(body) >= 16:
            fmt, channels, rate, _byte_rate, align, bits = struct.unpack("<HHIIHH", body[:16])
            if fmt not in (1, 3, 0xFFFE):  # 3: IEEE float, should a WAV ever say so
                raise ValueError(f"WAV format {fmt:#x} is not PCM")
            if fmt == 3:
                sys.argv.append("--float")
    if not (8000 <= rate <= 192000 and channels in (1, 2) and bits in (16, 24, 32)):
        raise ValueError(f"unsupported {rate} Hz / {channels} ch / {bits} bit")
    width = align // channels if align and align % channels == 0 else bits // 8
    if (bits, width) not in SND_PCM_FORMAT:
        raise ValueError(f"unsupported {bits} bit in {width} bytes")
    return rate, channels, bits, width


def read_sinks() -> list[str]:
    try:
        return [s for s in Path(SINKS_FILE).read_text().split("\n") if s.strip()]
    except OSError:
        return []


def read_target_ms(path: str) -> float:
    try:
        value = float(Path(path).read_text().strip())
    except (OSError, ValueError):
        return DEFAULT_TARGET_MS
    return min(3000.0, max(0.0, value))


def write_status(data: dict) -> None:
    tmp = f"{STATUS_FILE}.tmp"
    try:
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, STATUS_FILE)
    except OSError:
        pass


def read_available(fd: int, limit: int = 1 << 20) -> bytes | None:
    """Everything readable now (fd is non-blocking); None at the end of input."""
    parts: list[bytes] = []
    size = 0
    while size < limit:
        try:
            chunk = os.read(fd, 65536)
        except BlockingIOError:
            break
        if not chunk:
            if not parts:
                return None
            break
        parts.append(chunk)
        size += len(chunk)
    return b"".join(parts)


def discard(src: int) -> None:
    while os.read(src, 65536):
        pass


def is_hdmi(name: str) -> bool:
    card = name.partition("CARD=")[2].partition(",")[0]
    try:
        info = Path(f"/proc/asound/{card}/pcm0p/info").read_text(errors="replace") if card else ""
    except OSError:
        info = ""
    return "bcm2835 HDMI" in info


class Pcm:
    """A card's playback PCM, non-blocking, through libasound."""

    def __init__(self, name: str, rate: int, channels: int, fmt: int) -> None:
        self.lib = ctypes.CDLL("libasound.so.2")
        self.lib.snd_pcm_writei.restype = ctypes.c_long
        self.lib.snd_pcm_writei.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_ulong]
        self.lib.snd_pcm_delay.argtypes = [ctypes.c_void_p, ctypes.POINTER(ctypes.c_long)]
        self.lib.snd_pcm_recover.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        self.lib.snd_pcm_prepare.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_drop.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_close.argtypes = [ctypes.c_void_p]
        self.lib.snd_pcm_state.argtypes = [ctypes.c_void_p]
        self.lib.snd_strerror.restype = ctypes.c_char_p
        self.handle = ctypes.c_void_p()
        err = self.lib.snd_pcm_open(
            ctypes.byref(self.handle), name.encode(), SND_PCM_STREAM_PLAYBACK, SND_PCM_NONBLOCK
        )
        if err < 0:
            raise OSError(f"open {name}: {self.strerror(err)}")
        self.lib.snd_pcm_set_params.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_uint, ctypes.c_uint, ctypes.c_int, ctypes.c_uint,
        ]
        err = self.lib.snd_pcm_set_params(
            self.handle, fmt, SND_PCM_ACCESS_RW_INTERLEAVED, channels, rate, 1, HDMI_BUFFER_US if is_hdmi(name) else DEVICE_BUFFER_US
        )
        if err < 0:
            self.close()
            raise OSError(f"set params {rate} Hz x {channels}: {self.strerror(err)}")

    def strerror(self, err: int) -> str:
        return (self.lib.snd_strerror(err) or b"?").decode(errors="replace")

    def write(self, data: bytes, frame: int) -> int:
        """Frames written (0 if the buffer is full); -1 after an underrun."""
        n = self.lib.snd_pcm_writei(self.handle, data, len(data) // frame)
        if n >= 0:
            return n
        if n == -EAGAIN:
            return 0
        if self.lib.snd_pcm_recover(self.handle, int(n), 1) < 0:
            raise OSError(f"write: {self.strerror(int(n))}")
        return -1

    def delay(self) -> int:
        if not self.handle:
            return 0  # closed: libasound aborts the whole process on it
        d = ctypes.c_long(0)
        if self.lib.snd_pcm_delay(self.handle, ctypes.byref(d)) < 0:
            return 0
        return max(0, d.value)

    def reset(self) -> None:
        self.lib.snd_pcm_drop(self.handle)
        self.lib.snd_pcm_prepare(self.handle)

    def close(self) -> None:
        if self.handle:
            self.lib.snd_pcm_drop(self.handle)
            self.lib.snd_pcm_close(self.handle)
            self.handle = ctypes.c_void_p()


def median(values: list[float]) -> float:
    s = sorted(values)
    return s[len(s) // 2]


class Relay:
    """What we hold for the codec, and the control that keeps its latency at
    the target. Separate from the I/O so it can be run against a fake PCM."""

    def __init__(self, pcm, rate: int, frame: int, target_ms: float, now: float) -> None:
        self.pcm = pcm
        self.rate = rate
        self.frame = frame
        self.asked_ms = target_ms  # the user's delay; target_ms is what we can do
        # A new delay waits for the next arrival: a jump is sized by the latency
        # right after one. Between arrivals it reads up to a lump (125 ms) low.
        self.pending_ms = target_ms
        self.lumps: deque[tuple[float, int]] = deque()  # (time, frames) per arrival
        self.underrun_at: deque[float] = deque()
        self.peer_floor_ms = 0.0  # the highest floor of the other cards
        self.own_floor_ms = 0.0
        self.leader: Relay | None = None  # the card this one is held against
        self.followers: list[Relay] = []
        self.errors: list[float] = []  # against the leader, one per arrival
        self.judge_at = now + FOLLOW_WINDOW_S
        self.floor_ms = self._floor(now)
        self.target_ms = max(target_ms, self.floor_ms)
        self.buf = bytearray()  # held, not yet handed to the codec
        self.out = b""  # corrected chunk being written
        self.started = False
        self.stuck_since: float | None = None  # the card's buffer has been full since
        self.peak = -1.0  # highest arrival latency in this second
        self.peak_end = now + 1.0
        self.peaks: list[float] = []  # one per second, judged per window
        self.correction = 0  # frames still to drop (+) or repeat (-)
        self.step = 0  # one correction every `step` frames
        self.countdown = 0
        self.stats = {"underruns": 0, "dropped": 0, "repeated": 0, "jumps": 0}

    def latency_ms(self) -> float:
        held = (len(self.buf) + len(self.out)) // self.frame
        return (held + (self.pcm.delay() if self.started else 0)) * 1000.0 / self.rate

    def _floor(self, now: float) -> float:
        while self.lumps and now - self.lumps[0][0] > LUMP_S:
            self.lumps.popleft()
        while self.underrun_at and now - self.underrun_at[0] > UNDERRUN_MEMORY_S:
            self.underrun_at.popleft()
        if self.lumps:
            # Not the biggest: the catch-up after a Bluetooth stall is one huge
            # arrival that says nothing about the next minute. Underruns pad.
            sizes = sorted(n for _, n in self.lumps)
            lump_ms = sizes[int(len(sizes) * 0.9)] * 1000.0 / self.rate
        else:
            lump_ms = FIRST_LUMP_MS
        pad = min(4, len(self.underrun_at)) * UNDERRUN_PAD_MS
        self.own_floor_ms = lump_ms + DEVICE_BUFFER_US / 1000 + FLOOR_MARGIN_MS + pad
        # Cards that play together share the latency of the slowest one.
        return max(self.own_floor_ms, self.peer_floor_ms)

    def _leads(self) -> Relay | None:
        lead = self.leader
        return lead if lead is not None and lead.started and self.started else None

    def _error_ms(self, lead: Relay) -> float:
        """How much too late this card is, measured against the leader. Only
        right after both got the same data."""
        apart = self.target_ms - lead.target_ms
        if self.asked_ms < self.floor_ms and lead.asked_ms < lead.floor_ms:
            apart = 0.0  # both as early as they can: together
        return self.latency_ms() - lead.latency_ms() - apart

    def _follow(self, lead: Relay, now: float) -> None:
        if not self.correction and not lead.correction:  # one at work would be measured half done
            self.errors.append(self._error_ms(lead))
        if now < self.judge_at or len(self.errors) < 8:
            return
        self.judge_at = now + FOLLOW_WINDOW_S
        err_ms = median(self.errors)
        self.errors.clear()
        if abs(err_ms) > FOLLOW_JUMP_MS:
            self._jump(err_ms)
        elif abs(err_ms) > FOLLOW_DEAD_MS:
            self._correct(err_ms, FOLLOW_WINDOW_S)

    def _correct(self, err_ms: float, seconds: float) -> None:
        """Take it out one frame at a time, spread over so many seconds."""
        self.correction = int(err_ms * self.rate / 1000)
        self.step = max(MIN_STEP, int(seconds * self.rate / max(1, abs(self.correction))))
        self.countdown = self.step
        for other in self.followers:  # the same at the same time: they stay in step
            other._correct(err_ms, seconds)

    def set_target(self, asked_ms: float) -> None:
        """The user's delay, or the floor if that is lower."""
        self.asked_ms = asked_ms
        target_ms = max(asked_ms, self.floor_ms)
        if abs(target_ms - self.target_ms) >= 5 or (asked_ms >= self.floor_ms and abs(target_ms - self.target_ms) >= 1):
            step_ms = self.target_ms - target_ms
            self.target_ms = target_ms
            self.peaks.clear()
            self.errors.clear()
            if self.started:
                # Move at once, by just the difference: sized by the latency it
                # would take in how late this one arrival happens to be.
                self._jump(step_ms)

    def feed(self, data: bytes, now: float) -> None:
        self.buf += data
        self.lumps.append((now, len(data) // self.frame))
        floor = self._floor(now)
        if abs(floor - self.floor_ms) >= 5 or self.pending_ms != self.asked_ms:
            self.floor_ms = floor
            self.set_target(self.pending_ms)
        if self.started:
            # The newest frame plays this long after it came in. Between
            # arrivals the figure only falls, so the peak of each second is
            # the one to watch: dips (a Bluetooth stall) never pull it down.
            self.peak = max(self.peak, self.latency_ms())
            lead = self._leads()
            if lead:
                self._follow(lead, now)
        self.pump(now)

    def _jump(self, err_ms: float) -> None:
        frames = int(abs(err_ms) * self.rate / 1000)
        if err_ms > 0:
            take = min(frames, len(self.buf) // self.frame) * self.frame
            del self.buf[:take]
        else:
            self.buf[0:0] = bytes(frames * self.frame)
        self.stats["jumps"] += 1

    def _judge(self, now: float) -> None:
        if now < self.peak_end:
            return
        self.peak_end = now + 1.0
        if self.peak >= 0 and not self.correction:
            self.peaks.append(self.peak)
        self.peak = -1.0
        if len(self.peaks) < WINDOW_S:
            return
        err_ms = median(self.peaks) - self.target_ms
        self.peaks.clear()
        if self._leads():
            return
        if abs(err_ms) > JUMP_MS:
            for relay in (self, *self.followers):
                relay._jump(err_ms)
        elif abs(err_ms) > DEAD_MS:
            self._correct(err_ms, WINDOW_S)

    def _chunk(self) -> bytes:
        """Up to 20 ms from buf, with the pending correction worked in."""
        frame = self.frame
        n = min(len(self.buf) // frame, max(1, self.rate // 50))
        chunk = bytearray(self.buf[: n * frame])
        del self.buf[: n * frame]
        if self.correction and self.step:
            pos = self.countdown
            while pos < n and self.correction:
                at = pos * frame
                if self.correction > 0:
                    del chunk[at : at + frame]
                    self.correction -= 1
                    self.stats["dropped"] += 1
                    n -= 1
                else:
                    chunk[at:at] = chunk[at : at + frame]
                    self.correction += 1
                    self.stats["repeated"] += 1
                    n += 1
                pos += self.step
            self.countdown = max(0, pos - n)
        return bytes(chunk)

    def pump(self, now: float) -> None:
        target_frames = int(self.target_ms * self.rate / 1000)
        if not self.started:
            if len(self.buf) // self.frame < target_frames:
                return
            # Late start: keep only the newest TARGET.
            del self.buf[: (len(self.buf) // self.frame - target_frames) * self.frame]
            self.started = True
            self.peaks.clear()
            self.errors.clear()
            self.peak = -1.0
            self.peak_end = now + 1.0
            self.correction = 0
        while True:
            if not self.out:
                if not self.buf:
                    break
                self.out = self._chunk()
            n = self.pcm.write(self.out, self.frame)
            if n:
                self.stuck_since = None
            if n < 0:  # the codec ran dry: we had nothing to give
                self.stats["underruns"] += 1
                self.underrun_at.append(now)
                self.floor_ms = self._floor(now)
                self.target_ms = max(self.asked_ms, self.floor_ms)
                self.started = False
                self.out = b""
                self.pcm.reset()
                return
            if n == 0:
                if self.stuck_since is None:
                    self.stuck_since = now
                elif now - self.stuck_since > STUCK_S:
                    raise OSError("the card stopped taking sound")
                break
            self.out = self.out[n * self.frame :]
        self._judge(now)


class Sinks:
    """One Relay per card, following SINKS_FILE. A card that fails is closed and
    tried again; the others play on."""

    def __init__(self, rate: int, channels: int, fmt: int, frame: int) -> None:
        self.rate, self.channels, self.fmt, self.frame = rate, channels, fmt, frame
        self.relays: dict[str, Relay] = {}
        self.errors: dict[str, str] = {}
        self.retry_at: dict[str, float] = {}
        self.hdmi: set[str] = set()  # those with the screen's delay

    def close(self, name: str) -> None:
        relay = self.relays.pop(name, None)
        if relay is not None:
            relay.pcm.close()
            # Nobody measures against it until refresh() picks another leader.
            for other in self.relays.values():
                if other.leader is relay:
                    other.leader = None
                other.followers = [r for r in other.followers if r is not relay]

    def fail(self, name: str, exc: OSError, now: float) -> None:
        self.close(name)
        if self.errors.get(name) != str(exc):
            log(f"{name}: {exc}; the others play on")
        self.errors[name] = str(exc)[:200]
        self.retry_at[name] = now + REOPEN_S

    def refresh(self, now: float) -> None:
        wanted = read_sinks()
        for name in [n for n in self.relays if n not in wanted]:
            self.close(name)
        for name in [n for n in self.errors if n not in wanted]:
            del self.errors[name]
            self.retry_at.pop(name, None)
        target, hdmi_target = read_target_ms(TARGET_FILE), read_target_ms(HDMI_TARGET_FILE)
        for name in wanted:
            if name in self.relays or now < self.retry_at.get(name, 0.0):
                continue
            try:
                pcm = Pcm(name, self.rate, self.channels, self.fmt)
            except OSError as exc:
                self.fail(name, exc, now)
                continue
            self.errors.pop(name, None)
            (self.hdmi.add if is_hdmi(name) else self.hdmi.discard)(name)
            self.relays[name] = Relay(pcm, self.rate, self.frame, hdmi_target if name in self.hdmi else target, now)
            log(f"{self.rate} Hz x {self.channels} -> {name}")
        cards = self.cards()
        for relay in cards:
            relay.peer_floor_ms = max((r.own_floor_ms for r in cards if r is not relay), default=0.0)
        lead = next((r for n, r in self.relays.items() if r in cards and n not in self.hdmi), None)
        for relay in self.relays.values():
            relay.leader = lead if relay is not lead and relay in cards else None
            relay.followers = [r for r in cards if r is not lead] if relay is lead else []
        for name, relay in self.relays.items():
            relay.pending_ms = hdmi_target if name in self.hdmi else target

    def cards(self) -> list[Relay]:
        return [r for n, r in self.relays.items() if n != FMTX_SINK]

    def feed(self, data: bytes, now: float) -> None:
        # The leader first: the others measure against it with the same data in.
        for name, relay in sorted(self.relays.items(), key=lambda x: x[1].leader is not None):
            try:
                if data:
                    relay.feed(data, now)
                else:
                    relay.pump(now)
            except OSError as exc:  # pulled out
                self.fail(name, exc, now)

    def status(self) -> dict:
        out: dict = {"t": time.time(), "rate": self.rate, "playing": any(r.started for r in self.relays.values())}
        cards = self.cards()
        if cards:
            worst = max(cards, key=lambda r: r.floor_ms)
            out.update(
                latency_ms=round(worst.latency_ms(), 1),
                target_ms=worst.target_ms,
                asked_ms=worst.asked_ms,
                floor_ms=round(worst.floor_ms),
                **{k: sum(r.stats[k] for r in cards) for k in worst.stats},
            )
        out["sinks"] = {
            n: {"playing": r.started, "latency_ms": round(r.latency_ms(), 1),
                "target_ms": round(r.target_ms, 1), **r.stats} for n, r in self.relays.items()
        }
        if self.errors:
            out["error"] = "; ".join(f"{n}: {e}" for n, e in self.errors.items())[:300]
        return out


def main() -> int:
    src = sys.stdin.fileno()
    try:
        rate, channels, bits, width = parse_header(src)
    except ValueError as exc:
        log(f"{exc}; nothing to the wired cards")
        discard(src)
        return 0
    frame = channels * width
    # --float: the WAV says "PCM, 32 bit", but it is float (the plug in front of
    # safydo_multi's tap keeps mpv's float for the speaker's delay line).
    fmt = SND_PCM_FORMAT_FLOAT_LE if "--float" in sys.argv[1:] and (bits, width) == (32, 4) else SND_PCM_FORMAT[(bits, width)]

    os.set_blocking(src, False)
    sinks = Sinks(rate, channels, fmt, frame)
    pending = b""  # input short of a whole frame
    next_refresh = next_status = 0.0
    try:
        while True:
            now = time.monotonic()
            if now >= next_refresh:
                next_refresh = now + 1.0
                sinks.refresh(now)
            readable, _, _ = select.select([src], [], [], POLL_S)
            now = time.monotonic()
            data = b""
            if readable:
                # All that is there: a chunk the writer handed over in one go
                # counts as one arrival (its newest frame is the one to time).
                got = read_available(src)
                if got is None:
                    break
                got = pending + got
                whole = len(got) // frame * frame
                data, pending = got[:whole], got[whole:]
            sinks.feed(data, now)
            if now >= next_status:
                next_status = now + STATUS_EVERY
                write_status(sinks.status())
    finally:
        last = sinks.status()
        for name in list(sinks.relays):
            sinks.close(name)
        write_status({**last, "t": time.time(), "playing": False})
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, KeyboardInterrupt):
        sys.exit(0)
