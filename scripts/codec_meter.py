#!/usr/bin/python3 -I
"""Codec Zero live input: pass the capture to mpv and measure it (docs/codec-zero.md).

Started by codec_capture.sh as
    codec_meter.py FIFO LEVEL_FILE -- arecord ARGS...
It opens the FIFO first (that blocks until mpv opens it to read), and only then
starts arecord. Started the other way round, arecord would fill the pipe while
nobody reads it, and that backlog would stay as latency in front of a live mic.

Every byte goes on to the FIFO unchanged, as soon as it arrives. On the way the
signal (S16_LE, 2 channels) is measured: peak and RMS per channel over 50 ms
windows, written to LEVEL_FILE (tmpfs) 20 times a second as
    {"t": unix time, "peak": [l, r], "rms": [l, r], "clip": bool}   (dBFS)
The backend sends that to the UI's input meters (CodecZero.input_level).

Python 3.13 has no audioop and the board has no numpy, so the arithmetic stays
in C where it can (array slicing, math.sumprod), and the meter looks at every
4th frame for the peak and every 16th for the RMS, once per 50 ms window:
plenty for a meter, about 1-2 % of a Pi 3 A+ core instead of 13 %.

Exit status: arecord's own (1 when stopped, as the unit expects), 0 on SIGTERM.
"""

from __future__ import annotations

import json
import math
import os
import signal
import subprocess
import sys
import time
from array import array

WINDOW_S = 0.05
FRAME_BYTES = 4  # S16_LE stereo
RATE = 48000
FLOOR_DB = -90.0
CLIP = 32600  # within 0.04 dB of full scale
PEAK_STEP = 4
RMS_STEP = 16


# Sum of squares in C where the interpreter has it (3.12+, Trixie); the
# generator is the Bookworm (3.11) fallback.
if hasattr(math, "sumprod"):
    def _sumsq(xs) -> float:
        return float(math.sumprod(xs, xs))
else:
    def _sumsq(xs) -> float:
        return float(sum(x * x for x in xs))


INPUT_FILE = "/run/audio-player/codec_input"  # line_in | mic, written by the backend


def _read(path: str) -> str:
    try:
        with open(path) as fh:
            return fh.read().strip()
    except OSError:
        return ""


class Copy:
    """The same audio for the stream Safydo sends out (restream_engine.py), while
    that reads its FIFO. It never holds the player up: what isn't taken is lost."""

    def __init__(self, path: str) -> None:
        self.path, self.fd, self.look_at, self.owed = path, -1, 0.0, b""

    def write(self, data: bytes) -> None:
        now = time.monotonic()
        if self.fd < 0:
            if now < self.look_at:
                return
            self.look_at = now + 1
            try:
                self.fd = os.open(self.path, os.O_WRONLY | os.O_NONBLOCK)
            except OSError:
                return  # nobody reads
            self.owed = b""
        view = memoryview(self.owed + data)
        self.owed = b""
        try:
            while view:
                view = view[os.write(self.fd, view):]
        except BlockingIOError:
            keep = len(view) % FRAME_BYTES
            self.owed = bytes(view[len(view) - keep:]) if keep else b""
        except OSError:
            os.close(self.fd)
            self.fd = -1


def db(value: float) -> float:
    if value <= 0:
        return FLOOR_DB
    return max(FLOOR_DB, round(20 * math.log10(value / 32768.0), 1))


def main() -> int:
    if len(sys.argv) < 5 or sys.argv[3] != "--":
        print("usage: codec_meter.py FIFO LEVEL_FILE -- arecord ARGS...", file=sys.stderr)
        return 2
    fifo, level_file, cmd = sys.argv[1], sys.argv[2], sys.argv[4:]
    tmp = level_file + ".tmp"
    proc: subprocess.Popen | None = None

    def cleanup() -> None:
        for path in (level_file, tmp):
            try:
                os.unlink(path)
            except OSError:
                pass

    def on_term(signum, frame):  # noqa: ARG001
        if proc is not None and proc.poll() is None:
            proc.terminate()
        cleanup()
        os._exit(0)

    signal.signal(signal.SIGTERM, on_term)
    signal.signal(signal.SIGINT, on_term)

    out = os.open(fifo, os.O_WRONLY)  # blocks until mpv reads
    # Then non-blocking: while mpv is paused the FIFO fills, and a blocked
    # write let arecord's pipe fill and overrun too, leaving ~0.7 s of stale
    # audio ahead of the live input on unpause. Now what mpv does not take is
    # dropped (whole frames only, so the stereo stream never shifts).
    os.set_blocking(out, False)
    owed = b""  # the end of a partly written frame, sent before anything new
    copy = Copy(os.path.join(os.path.dirname(fifo), "codec_restream.fifo"))
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, bufsize=0)
    src = proc.stdout.fileno()

    # The mic is one capsule on both ADC channels, and the codec's ALC works
    # per channel: the two drift apart (seen: -27 vs -40 dB) and the voice
    # moves to one side. So for the mic, the left channel is sent on both.
    mono = _read(INPUT_FILE) == "mic"
    carry = b""  # a partial frame, kept for the next read (mono only)
    window = bytearray()  # what arrived in the current 50 ms
    window_end = time.monotonic() + WINDOW_S
    try:
        while True:
            data = os.read(src, 16384)  # whatever is there: no added latency
            if not data:
                break
            if mono:
                buf = carry + data
                usable = len(buf) - len(buf) % FRAME_BYTES
                carry = buf[usable:]
                frames = array("h")
                frames.frombytes(buf[:usable])
                frames[1::2] = frames[0::2]  # left on both, in C
                data = frames.tobytes()
                if not data:
                    continue
            copy.write(data)
            view = memoryview(owed + data if owed else data)
            owed = b""
            while view:
                try:
                    view = view[os.write(out, view):]
                except BlockingIOError:
                    keep = len(view) % FRAME_BYTES
                    owed = bytes(view[len(view) - keep:]) if keep else b""
                    break
            window += data
            now = time.monotonic()
            if now < window_end:
                continue
            # Measured once per window, not per read: the per-call overhead
            # was most of the cost (13 % of a 3 A+ core at first).
            usable = len(window) - len(window) % FRAME_BYTES
            if usable:
                samples = array("h")
                samples.frombytes(window[:usable])
                peak, rms = [0, 0], [0.0, 0.0]
                # Every element costs ~0.7 us in Python on a Pi 3 A+, so: peak
                # from every PEAK_STEP-th frame, RMS from every RMS_STEP-th
                # (12 and 3 kHz worth; clipping comes in runs, it still shows),
                # and the mono mic measured once. Was 13 % of a core, exact.
                for ch in ((0,) if mono else (0, 1)):
                    side = samples[ch::2 * PEAK_STEP]
                    peak[ch] = max(max(side), -min(side)) if side else 0
                    sub = samples[ch::2 * RMS_STEP]
                    rms[ch] = math.sqrt(_sumsq(sub) / len(sub)) if sub else 0.0
                if mono:
                    peak[1], rms[1] = peak[0], rms[0]
                level = {
                    "t": round(time.time(), 3),
                    "peak": [db(peak[0]), db(peak[1])],
                    "rms": [db(rms[0]), db(rms[1])],
                    "clip": max(peak) >= CLIP,
                }
                try:
                    with open(tmp, "w") as fh:
                        json.dump(level, fh)
                    os.replace(tmp, level_file)
                except OSError:
                    pass
            del window[:usable]
            window_end = now + WINDOW_S
    except BrokenPipeError:
        pass  # mpv closed the FIFO: the session is over, as arecord would see it
    finally:
        cleanup()
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                proc.kill()
    code = proc.returncode
    return 1 if code is None or code < 0 else code


if __name__ == "__main__":
    sys.exit(main())
