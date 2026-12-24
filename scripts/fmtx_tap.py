#!/usr/bin/python3 -I
"""Copy of the audio for the FM transmitter (docs/fm-tx.md).

ALSA's `file` plugin (config/alsa/50-safydo-fmtx.conf) starts this through
popen each time mpv opens its output, and writes everything mpv plays to our
stdin as a WAV stream, while the same audio goes on to its slave: the Bluetooth
speaker (safydo_fmtx) or the snd-aloop loopback card (safydo_fmtx_alone). The
slave sets the pace; txengine reads the FIFO at its own clock and corrects the
drift between the two.

This must never hold the slave up: the plugin's writes to us block, so stdin is
always read at once. txengine pulls: we write whenever the FIFO has room, so its
own input buffer (0.5 s) and the FIFO (64 KB) stay full and it never runs short
between its 60 ms blocks. The relay's own buffer covers what those can't.
mpv writes in bursts: it fills its 0.5 s ALSA buffer at the start, and every
Bluetooth stall (0.5-0.9 s, see stream_settings) stops the writes to us too,
followed by a catch-up burst. We hold TARGET_S before the first write, and past
MAX_S drop back to TARGET_S (only if txengine stops reading). Slow clock drift
between the speaker and txengine's crystal moves our buffer by about
50 ppm, about 0.2 s an hour.

History (2026-12-02): v1 passed data on as it came and dropped what didn't fit
the FIFO. v2 sent at the input rate by the clock, which left txengine only the
slack it happened to start with, often less than one block. It ran short on
most blocks (2 million silent samples a minute). Both sounded "distorted at any
gain". The audio we hand over measured clean (1 kHz: THD+N -63 dB, no
discontinuities); the gaps were downstream.

txengine wants S16LE: 24- and 32-bit input (LDAC, aptX HD) is cut to its top 16
bits. RATE_FILE gets the rate and channel count (the backend restarts txengine
when they change); LEVEL_FILE gets the input meter ten times a second, measured on what
is sent to txengine: peak per channel (dBFS), samples at full scale, drops.
"""

from __future__ import annotations

import errno
import json
import math
import os
import select
import struct
import sys
import time
from array import array

RUN = "/run/audio-player"
FIFO = f"{RUN}/fmtx.fifo"
RATE_FILE = f"{RUN}/fmtx.rate"
LEVEL_FILE = f"{RUN}/fmtx.level"
# Diagnostics: if DEBUG_FLAG exists when the relay starts, the first DEBUG_S of
# what it sends txengine is also written to DEBUG_DUMP (raw S16LE).
DEBUG_FLAG = f"{RUN}/fmtx.debug"
DEBUG_DUMP = f"{RUN}/fmtx_sent.raw"
DEBUG_S = 10
TARGET_S = 1.0  # held before the first write: covers a Bluetooth stall
MAX_S = 3.0
REOPEN_EVERY = 1.0
LEVEL_EVERY = 0.1


def read_exact(fd: int, n: int) -> bytes:
    out = b""
    while len(out) < n:
        chunk = os.read(fd, n - len(out))
        if not chunk:
            break
        out += chunk
    return out


def parse_header(fd: int) -> tuple[int, int, int, int]:
    """(rate, channels, bits, bytes per sample) from the RIFF header; leaves
    fd at the data."""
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
            if fmt not in (1, 0xFFFE):
                raise ValueError(f"WAV format {fmt:#x} is not PCM")
    if not (8000 <= rate <= 192000 and channels in (1, 2) and bits in (16, 24, 32)):
        raise ValueError(f"unsupported {rate} Hz / {channels} ch / {bits} bit")
    # S24_LE sits in 4 bytes: the block align gives the container, not the bits.
    width = align // channels if align and align % channels == 0 else bits // 8
    if width < 2 or width < bits // 8:
        raise ValueError(f"bad block align {align}")
    return rate, channels, bits, width


def to_s16(data: bytes, width: int) -> bytes:
    """MSB-aligned little-endian samples of `width` bytes -> S16LE."""
    if width == 2:
        return data
    out = bytearray(len(data) // width * 2)
    out[0::2] = data[width - 2 :: width]
    out[1::2] = data[width - 1 :: width]
    return bytes(out)


def s24_in_32_to_s16(data: bytes) -> bytes:
    """ALSA S24_LE: 24 bits LSB-aligned in 4 bytes -> its top 16 bits."""
    out = bytearray(len(data) // 2)
    out[0::2] = data[1::4]
    out[1::2] = data[2::4]
    return bytes(out)


def write_file(path: str, text: str) -> None:
    tmp = f"{path}.tmp"
    try:
        with open(tmp, "w") as f:
            f.write(text)
        os.replace(tmp, path)
    except OSError as exc:  # never stop the copy (or the speaker) over this
        print(f"fmtx_tap: cannot write {path}: {exc}", file=sys.stderr)


def dbfs(peak: int) -> float:
    return round(20 * math.log10(peak / 32768), 1) if peak > 0 else -120.0


class Meter:
    """Input level over LEVEL_EVERY windows, at C speed (max/min/count)."""

    def __init__(self, channels: int, rate: int) -> None:
        self.channels = channels
        self.rate = rate
        self.peak = [0] * channels
        self.clipped = 0
        self.clipped_total = 0
        self.dropped_frames = 0
        self.next_write = 0.0

    def feed(self, s16: bytes) -> None:
        samples = array("h")
        samples.frombytes(s16)
        if sys.byteorder != "little":
            samples.byteswap()
        for ch in range(self.channels):
            part = samples[ch :: self.channels]
            if part:
                self.peak[ch] = max(self.peak[ch], max(part), -min(part))
        hits = samples.count(32767) + samples.count(-32768)
        self.clipped += hits
        self.clipped_total += hits

    def flush(self, buffered_bytes: int, frame: int, reader: bool) -> None:
        now = time.monotonic()
        if now < self.next_write:
            return
        self.next_write = now + LEVEL_EVERY
        peaks = self.peak if self.channels == 2 else self.peak * 2
        write_file(
            LEVEL_FILE,
            json.dumps(
                {
                    "t": time.time(),
                    "peak_dbfs": [dbfs(p) for p in peaks],
                    "clipped": self.clipped,
                    "clipped_total": self.clipped_total,
                    "dropped_ms": round(self.dropped_frames * 1000 / self.rate),
                    "buffered_ms": round(buffered_bytes / frame * 1000 / self.rate),
                    "reader": reader,
                    "rate": self.rate,
                }
            ),
        )
        self.peak = [0] * self.channels
        self.clipped = 0


def main() -> int:
    src = sys.stdin.fileno()
    try:
        rate, channels, bits, width = parse_header(src)
    except ValueError as exc:
        print(f"fmtx_tap: {exc}; passing nothing to the transmitter", file=sys.stderr)
        while os.read(src, 65536):
            pass
        return 0
    write_file(RATE_FILE, f"{rate} {channels}\n")
    if bits == 24 and width == 4:
        convert = s24_in_32_to_s16
    else:
        convert = lambda d: to_s16(d, width)  # noqa: E731

    in_frame = channels * width
    frame = channels * 2
    target = int(TARGET_S * rate) * frame
    limit = int(MAX_S * rate) * frame
    meter = Meter(channels, rate)
    pending = b""  # input bytes short of a whole frame
    buf = bytearray()  # converted, not yet in the FIFO
    fifo = -1
    next_open = 0.0
    started = False  # the first TARGET_S is in
    dump = open(DEBUG_DUMP, "wb") if os.path.exists(DEBUG_FLAG) else None  # noqa: SIM115
    dump_left = DEBUG_S * rate * frame

    while True:
        if fifo < 0 and time.monotonic() >= next_open:
            try:
                fifo = os.open(FIFO, os.O_WRONLY | os.O_NONBLOCK)
                started = False
            except OSError:  # ENXIO: no reader; ENOENT: no FIFO yet
                next_open = time.monotonic() + REOPEN_EVERY

        wfds = [fifo] if (fifo >= 0 and started and buf) else []
        readable, writable, _ = select.select([src], wfds, [], LEVEL_EVERY)
        if readable:
            data = os.read(src, 65536)
            if not data:
                break
            data = pending + data
            whole = len(data) // in_frame * in_frame
            pending = data[whole:]
            s16 = convert(data[:whole])
            if fifo >= 0:
                buf += s16
            else:
                meter.dropped_frames += len(s16) // frame

        if len(buf) > limit:  # txengine stopped reading: keep the newest TARGET_S
            excess = (len(buf) - target) // frame * frame
            del buf[:excess]
            meter.dropped_frames += excess // frame
        if fifo >= 0 and not started and len(buf) >= target:
            started = True
        if fifo >= 0 and started and buf and (writable or not readable):
            try:
                while buf:
                    n = os.write(fifo, buf[:65536])
                    # Metered as sent: exactly what txengine gets.
                    meter.feed(bytes(buf[: n // frame * frame]))
                    if dump is not None:
                        dump.write(buf[: min(n, dump_left)])
                        dump_left -= n
                        if dump_left <= 0:
                            dump.close()
                            dump = None
                    del buf[:n]
            except BlockingIOError:
                pass  # full: txengine has all it can hold
            except OSError as exc:
                if exc.errno != errno.EPIPE:
                    raise
                # The reader went away (txengine restarting): drop, retry later.
                os.close(fifo)
                fifo = -1
                meter.dropped_frames += len(buf) // frame
                buf.clear()
                next_open = time.monotonic() + REOPEN_EVERY
        meter.flush(len(buf), frame, fifo >= 0)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (BrokenPipeError, KeyboardInterrupt):
        sys.exit(0)
