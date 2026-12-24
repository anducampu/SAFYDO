"""Pimoroni Inky pHAT (black / white / red, and with yellow): find it and draw on it.

Four generations, each with its own commands (`version` here):

- **v1**: BUSY idles HIGH (low = busy); UC8151-style commands.
- **v2**: BUSY idles LOW (high = busy); SSD1675-style commands, own waveform.
- **v3**: 250x122, SSD1608, always with an ID EEPROM (display variant 11). Idles
  LOW like v2. Values from the vendor's inky_ssd1608.py.
- **v4**: 250x122 with yellow as a fourth colour, JD79661, ID EEPROM (display
  variant 23). BUSY idles HIGH like v1. Values from the vendor's
  inky_jd79661.py. **Never run on a real panel yet.**

v1 and v2 are 212x104.

Pins (docs/inky-phat.md): RST GPIO 27, BUSY GPIO 17, DC GPIO 22, SPI0 with CS0
(GPIO 8, 10, 11), and on later boards an ID EEPROM at I2C 0x50.

**BUSY is an output of the panel, and GPIO 17 is the Si4705 module's reset, which
that tuner's probe drives.** So `probe()` runs before every other probe and first
only listens: GPIO 17 is read with the Pi's pull-up, then its pull-down. A line
that holds its level against both is driven by a board and SAFYDO never drives it.
Only then is the panel reset (RST is its input) to see BUSY react.

Drawing runs in a short process of its own (`python3 -m
backend.services.inky_panel draw`, a picture description as JSON on stdin), so
Pillow's memory goes back to the system after every refresh.

Command sequences and waveforms: pimoroni/inky and pimoroni/inky-phat (MIT,
Copyright Pimoroni Ltd).
"""

from __future__ import annotations

import ctypes
import fcntl
import json
import os
import struct
import sys
import time
from pathlib import Path

RST, BUSY, DC = 27, 17, 22
CS, MOSI, SCLK = 8, 10, 11
EEPROM_ADDRESS = 0x50
SPIDEV = "/dev/spidev0.0"
SPI_HZ = 488_000
SPI_CHUNK = 4096
# Per version: the picture as you look at it, then the controller's columns (the
# picture's height rounded up to its RAM) and the first column that is visible.
SIZES = {1: (212, 104), 2: (212, 104), 3: (250, 122), 4: (250, 122)}
COLUMNS = {1: (104, 0), 2: (104, 0), 3: (136, 6), 4: (128, 6)}
# EEPROM display variant -> version: the red pHATs and the red/yellow one.
VARIANTS = {1: 2, 11: 3, 23: 4}
WHITE, BLACK, RED, YELLOW = 0, 1, 2, 3
FOUR_COLOUR = (4,)
# Versions whose BUSY is low while busy, high when ready.
BUSY_LOW = (1, 4)
# Our colours -> the JD79661's two bits per pixel.
JD_CODES = {BLACK: 0, WHITE: 1, YELLOW: 2, RED: 3}
RESET_S = 0.1
REFRESH_TIMEOUT_S = 60.0
FONT_DIR = Path("/usr/share/fonts/truetype/dejavu")
# The panel was used since power-up (RAM file): it may sit in deep sleep, where
# BUSY says nothing until a reset.
USED_MARK = Path("/run/audio-player/inky_used")


class PanelError(OSError):
    pass


# --- SPI -------------------------------------------------------------------


class KernelSpi:
    """/dev/spidev0.0, mode 0, CS by the kernel."""

    _MODE = 0x40016B01      # SPI_IOC_WR_MODE
    _MESSAGE_1 = 0x40206B00  # SPI_IOC_MESSAGE(1)

    def __init__(self) -> None:
        self._fd = os.open(SPIDEV, os.O_RDWR)
        fcntl.ioctl(self._fd, self._MODE, struct.pack("B", 0))

    def send(self, data: bytes) -> None:
        for i in range(0, len(data), SPI_CHUNK):
            part = data[i : i + SPI_CHUNK]
            tx = ctypes.create_string_buffer(part, len(part))
            xfer = struct.pack(
                "=QQIIHBBBBBB", ctypes.addressof(tx), 0, len(part), SPI_HZ, 0, 8, 0, 0, 0, 0, 0
            )
            fcntl.ioctl(self._fd, self._MESSAGE_1, xfer)

    def close(self) -> None:
        os.close(self._fd)


class BitSpi:
    """The same by hand, for the probe while the SPI driver is off."""

    def __init__(self, lg, h) -> None:
        self.lg, self.h = lg, h
        lg.gpio_claim_output(h, CS, 1)
        lg.gpio_claim_output(h, SCLK, 0)
        lg.gpio_claim_output(h, MOSI, 0)

    def send(self, data: bytes) -> None:
        w, h = self.lg.gpio_write, self.h
        w(h, CS, 0)
        for byte in data:
            for bit in range(7, -1, -1):
                w(h, MOSI, byte >> bit & 1)
                w(h, SCLK, 1)
                w(h, SCLK, 0)
        w(h, CS, 1)

    def close(self) -> None:
        for pin, up in ((CS, True), (SCLK, False), (MOSI, False)):
            _to_input(self.lg, self.h, pin, up)


def _to_input(lg, h, pin: int, pull_up: bool) -> None:
    """Hand a line back as an input with a pull."""
    try:
        lg.gpio_free(h, pin)
    except Exception:
        pass
    try:
        lg.gpio_claim_input(h, pin, lg.SET_PULL_UP if pull_up else lg.SET_PULL_DOWN)
        lg.gpio_free(h, pin)
    except Exception:
        pass


# --- detection ----------------------------------------------------------------


def held_level(lg, h, pin: int = BUSY) -> int | None:
    """1 or 0 when a board holds the line at that level against both of the Pi's
    pulls; None when it just follows them (nothing drives it). Input only."""
    seen = []
    for pull in (lg.SET_PULL_UP, lg.SET_PULL_DOWN):
        try:
            lg.gpio_free(h, pin)
        except Exception:
            pass
        lg.gpio_claim_input(h, pin, pull)
        time.sleep(0.002)
        reads = {lg.gpio_read(h, pin) for _ in range(5)}
        if len(reads) != 1:
            return None
        seen.append(reads.pop())
    return seen[0] if seen[0] == seen[1] else None


def _watch(lg, h, seconds: float) -> set[int]:
    end = time.monotonic() + seconds
    seen = set()
    while True:
        seen.add(lg.gpio_read(h, BUSY))
        if time.monotonic() >= end:
            return seen


def _ask(lg, h, before: int | None) -> tuple[int | None, bool]:
    """Reset the panel and watch BUSY: (its idle level afterwards, whether it
    ever moved). A line that moves with RST or a soft reset is a panel's BUSY."""
    spi = None
    try:
        # Pulled away from the level it held, so letting go of it shows too.
        lg.gpio_free(h, BUSY)
        lg.gpio_claim_input(h, BUSY, lg.SET_PULL_UP if before == 0 else lg.SET_PULL_DOWN)
        lg.gpio_claim_output(h, DC, 0)
        lg.gpio_free(h, RST)
        lg.gpio_claim_output(h, RST, 0)
        seen = _watch(lg, h, RESET_S)
        lg.gpio_write(h, RST, 1)
        seen |= _watch(lg, h, RESET_S)
        level = held_level(lg, h)
        if level is not None:
            seen.add(level)
        if level == 0:
            # v2 only: 0x12 is its soft reset, and BUSY goes high while it runs.
            # On a v1 (idle high) 0x12 means "refresh", so it is never sent there.
            try:
                spi = KernelSpi() if os.path.exists(SPIDEV) else BitSpi(lg, h)
                spi.send(b"\x12")
                seen |= _watch(lg, h, 0.05)
            except Exception:  # SPI pins taken: go by what was seen so far
                pass
        return level, len(seen) > 1
    finally:
        if spi is not None:
            spi.close()
        _to_input(lg, h, DC, False)
        _to_input(lg, h, RST, True)


def parse_eeprom(raw: bytes) -> dict | None:
    """Pimoroni's record: width, height, colour, board version x10, display
    variant, write time as a Pascal string. None when it isn't one."""
    if len(raw) < 29:
        return None
    width, height, colour, pcb, variant = struct.unpack("<HHBBB", raw[:7])
    if not (50 <= width <= 1600 and 50 <= height <= 1600 and colour <= 7 and 0 < raw[7] <= 21):
        return None
    return {"width": width, "height": height, "colour": colour, "pcb": pcb / 10, "variant": variant}


def _read_eeprom(lg, h) -> dict | None:
    """Only called once GPIO 17 says a board is there: the two address bytes are
    a write, the same one the vendor's library sends."""
    from backend.services.si4705 import I2cDevBus, _BitBangBus, i2c_kernel_bus_present

    bus = None
    try:
        bus = (
            I2cDevBus(address=EEPROM_ADDRESS)
            if i2c_kernel_bus_present()
            else _BitBangBus(lg, h, address=EEPROM_ADDRESS)
        )
        bus.write(b"\x00\x00")
        return parse_eeprom(bus.read(29))
    except Exception:
        return None
    finally:
        if bus is not None:
            (bus.close if hasattr(bus, "close") else bus.release)()


def judge(level: int | None, moved: bool, eeprom: dict | None) -> dict:
    """What the answers mean. `found`: an Inky for sure. `maybe`: a board holds
    GPIO 17 but never moved it."""
    if eeprom and eeprom["variant"] not in VARIANTS:
        return {"found": False, "maybe": True, "version": None, "eeprom": eeprom, "unsupported": True}
    version = VARIANTS[eeprom["variant"]] if eeprom else {1: 1, 0: 2}.get(level)
    sure = version is not None and bool(eeprom or moved)
    return {"found": sure, "maybe": not sure, "version": version, "eeprom": eeprom, "unsupported": False}


def probe(may_reset: bool = False, tuner_configured: bool = False) -> dict | None | bool:
    """dict (see judge): a board holds GPIO 17. False: nothing does. None:
    couldn't ask.

    may_reset: SAFYDO already uses the panel, so it may be in deep sleep with
    BUSY undriven: reset it before saying it is gone.
    tuner_configured: config.txt is set up for the Si4705, whose reset (100k to
    ground) can read as "held low": then only a line held HIGH counts."""
    try:
        import lgpio as lg  # type: ignore
    except Exception:
        return None
    from backend.services.leds import _gpiochip_candidates

    for chip in _gpiochip_candidates():
        try:
            h = lg.gpiochip_open(chip)
        except Exception:
            continue
        restored = False
        try:
            # RST's boot-time pull is down, which could hold a panel in reset with
            # BUSY undriven. The weak pull-up releases it without driving it.
            lg.gpio_claim_input(h, RST, lg.SET_PULL_UP)
            time.sleep(0.12)
            level = held_level(lg, h)
            if tuner_configured and level == 0:
                level = None
            if level is None and not may_reset:
                restored = True
                if tuner_configured:
                    # As config.txt set them: RST low, INT pulled down.
                    lg.gpio_free(h, BUSY)
                    lg.gpio_claim_output(h, BUSY, 0)
                    lg.gpio_free(h, BUSY)
                    _to_input(lg, h, RST, False)
                    from backend.services.si4705 import set_reset

                    set_reset(False)
                else:
                    _to_input(lg, h, BUSY, False)
                    _to_input(lg, h, RST, False)
                return False
            before = level
            level, moved = _ask(lg, h, before)
            if level is not None and before != level:
                moved = True  # the reset woke it, or changed what it says
            if level is None and not moved and before is None:
                return False
            return judge(level, moved, _read_eeprom(lg, h))
        except Exception:
            continue
        finally:
            if not restored:
                _to_input(lg, h, BUSY, False)
            lg.gpiochip_close(h)
    return None


# --- the panel ------------------------------------------------------------------

# 7 voltage groups for each of 5 tables, then 5 timing bytes for each of 7 phases.
_LUT_HEAD = (
    0x48, 0xA0, 0x10, 0x10, 0x13, 0x00, 0x00,
    0x48, 0xA0, 0x80, 0x00, 0x03, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x48, 0xA5, 0x00, 0xBB, 0x00, 0x00, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
)
_LUT_HEAD_HT = (
    0x48, 0xA0, 0x10, 0x10, 0x13, 0x10, 0x10,
    0x48, 0xA0, 0x80, 0x00, 0x03, 0x80, 0x80,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
    0x48, 0xA5, 0x00, 0xBB, 0x00, 0x48, 0x00,
    0x00, 0x00, 0x00, 0x00, 0x00, 0x00, 0x00,
)
LUTS = {
    "red": _LUT_HEAD + (
        0x40, 0x0C, 0x20, 0x0C, 0x06,
        0x10, 0x08, 0x04, 0x04, 0x06,
        0x04, 0x08, 0x08, 0x10, 0x10,
        0x02, 0x02, 0x02, 0x40, 0x20,
        0x02, 0x02, 0x02, 0x02, 0x02,
        0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00,
    ),
    # "High-Temp" red, display variant 1 in the EEPROM.
    "red_ht": _LUT_HEAD_HT + (
        0x43, 0x0A, 0x1F, 0x0A, 0x04,
        0x10, 0x08, 0x04, 0x04, 0x06,
        0x04, 0x08, 0x08, 0x10, 0x0B,
        0x02, 0x04, 0x04, 0x40, 0x10,
        0x06, 0x06, 0x06, 0x02, 0x02,
        0x00, 0x00, 0x00, 0x00, 0x00,
        0x00, 0x00, 0x00, 0x00, 0x00,
    ),
}


LUT_SSD1608 = (
    0x02, 0x02, 0x01, 0x11, 0x12, 0x12, 0x22, 0x22, 0x66, 0x69,
    0x69, 0x59, 0x58, 0x99, 0x99, 0x88, 0x00, 0x00, 0x00, 0x00,
    0xF8, 0xB4, 0x13, 0x51, 0x35, 0x51, 0x51, 0x19, 0x01, 0x00,
)


def pack(pixels: list[bytes] | list[list[int]], version: int, rotation: int = 0) -> tuple[bytes, bytes]:
    """The picture's rows of colours -> the panel's (black, red) planes. The glass
    is taller than wide, so the picture is turned a quarter clockwise.
    v1: a set black bit is black. v2, v3: a set bit is white. Red: set is red."""
    width, height = SIZES[version]
    columns, offset = COLUMNS[version]
    if rotation == 180:
        pixels = [row[::-1] for row in pixels[::-1]]
    blank = bytes(width)
    pixels = [blank] * offset + list(pixels) + [blank] * (columns - offset - height)
    black, red = bytearray(), bytearray()
    for x in range(width):
        for start in range(0, columns, 8):
            b = r = 0
            for i in range(8):
                c = pixels[columns - 1 - (start + i)][x]
                on = (c != WHITE) if version == 1 else (c != BLACK)
                b = b << 1 | on
                r = r << 1 | (c == RED)
            black.append(b)
            red.append(r)
    return bytes(black), bytes(red)


def pack_four(pixels: list[bytes] | list[list[int]], version: int = 4, rotation: int = 0) -> bytes:
    """The same picture for the four-colour panel: one plane, two bits a pixel,
    four pixels a byte, in the same scan order as pack()."""
    width, height = SIZES[version]
    columns, offset = COLUMNS[version]
    if rotation == 180:
        pixels = [row[::-1] for row in pixels[::-1]]
    blank = bytes(width)
    pixels = [blank] * offset + list(pixels) + [blank] * (columns - offset - height)
    out = bytearray()
    for x in range(width):
        for start in range(0, columns, 4):
            byte = 0
            for i in range(4):
                byte = byte << 2 | JD_CODES[pixels[columns - 1 - (start + i)][x]]
            out.append(byte)
    return bytes(out)


class Panel:
    """One refresh, start to finish. Raises PanelError when BUSY doesn't behave."""

    def __init__(self, lg, h, spi, version: int, lut: str = "red") -> None:
        self.lg, self.h, self.spi = lg, h, spi
        self.version, self.lut = version, lut
        lg.gpio_claim_output(h, DC, 0)
        lg.gpio_claim_output(h, RST, 1)
        # Pulled towards "busy": a panel that is gone times out, never "ready".
        lg.gpio_claim_input(h, BUSY, lg.SET_PULL_DOWN if version in BUSY_LOW else lg.SET_PULL_UP)

    def busy(self) -> bool:
        return self.lg.gpio_read(self.h, BUSY) == (0 if self.version in BUSY_LOW else 1)

    def wait(self, timeout: float, what: str) -> None:
        end = time.monotonic() + timeout
        while self.busy():
            if time.monotonic() > end:
                raise PanelError(f"The e-paper stayed busy ({what})")
            time.sleep(0.01)

    def cmd(self, command: int, *data: int) -> None:
        self.lg.gpio_write(self.h, DC, 0)
        self.spi.send(bytes((command,)))
        if data:
            self.data(bytes(data))

    def data(self, data: bytes) -> None:
        self.lg.gpio_write(self.h, DC, 1)
        self.spi.send(data)

    def reset(self) -> None:
        self.lg.gpio_write(self.h, RST, 0)
        time.sleep(RESET_S)
        self.lg.gpio_write(self.h, RST, 1)
        time.sleep(RESET_S)
        if self.version not in BUSY_LOW:  # there 0x12 means "refresh"
            self.cmd(0x12)
            time.sleep(0.01)
        self.wait(2.0, "after reset")

    def show(self, *planes: bytes) -> float:
        """Returns the seconds the glass took."""
        self.reset()
        {1: self._start_v1, 2: self._start_v2, 3: self._start_v3, 4: self._start_v4}[self.version](*planes)
        t0 = time.monotonic()
        while not self.busy():  # a refresh always shows as busy: no busy, no refresh
            if time.monotonic() - t0 > 2.0:
                raise PanelError("The e-paper did not start refreshing")
            time.sleep(0.002)
        self.wait(REFRESH_TIMEOUT_S, "refreshing")
        took = time.monotonic() - t0
        if self.version == 1:
            self.cmd(0x50, 0x00)
            self.cmd(0x01, 0x02, 0x00, 0x00, 0x00)
            self.cmd(0x02)  # power off
        elif self.version == 2:
            self.cmd(0x10, 0x01)  # deep sleep; the next reset wakes it
        elif self.version == 4:
            self.cmd(0x02, 0x00)  # power off
            self.wait(10.0, "powering off")
            self.cmd(0x07, 0xA5)  # deep sleep; the next reset wakes it
        return took

    def _start_v1(self, black: bytes, red: bytes) -> None:
        self.cmd(0x01, 0x07, 0x00, 0x0A, 0x00)  # power setting
        self.cmd(0x06, 0x07, 0x07, 0x07)        # booster soft start
        self.cmd(0x04)                          # power on
        time.sleep(0.01)
        self.wait(5.0, "powering on")
        self.cmd(0x00, 0xCF)                    # panel setting
        self.cmd(0x50, 0x07)                    # VCOM / data interval, white border
        self.cmd(0x30, 0x29)                    # oscillator
        self.cmd(0x61, 0x68, 0x00, 0xD4)        # 104 x 212
        self.cmd(0x82, 0x0A)                    # VCOM DC
        self.cmd(0x92)                          # whole screen, not a window
        self.cmd(0x10)
        self.data(black)
        self.cmd(0x13)
        self.data(red)
        self.cmd(0x12)                          # refresh

    def _start_v2(self, black: bytes, red: bytes) -> None:
        rows = (212, 0)
        self.cmd(0x74, 0x54)              # analog block
        self.cmd(0x7E, 0x3B)              # digital block
        self.cmd(0x01, *rows, 0x00)       # gate setting
        self.cmd(0x03, 0x17)              # gate voltage
        self.cmd(0x04, 0x41, 0xAC, 0x32)  # source voltages
        self.cmd(0x3A, 0x07)              # dummy line period
        self.cmd(0x3B, 0x04)              # gate line width
        self.cmd(0x11, 0x03)              # X and Y count up
        self.cmd(0x2C, 0x3C)              # VCOM
        self.cmd(0x3C, 0x00)
        self.cmd(0x3C, 0x31)              # white border
        self.cmd(0x32, *LUTS[self.lut])
        self.cmd(0x44, 0x00, 104 // 8 - 1)
        self.cmd(0x45, 0x00, 0x00, *rows)
        for command, plane in ((0x24, black), (0x26, red)):
            self.cmd(0x4E, 0x00)
            self.cmd(0x4F, 0x00, 0x00)
            self.cmd(command)
            self.data(plane)
        self.cmd(0x22, 0xC7)
        self.cmd(0x20)                    # refresh

    def _start_v3(self, black: bytes, red: bytes) -> None:
        last = 250 - 1
        self.cmd(0x01, last, 0x00, 0x00)        # driver output: 250 lines
        self.cmd(0x3A, 0x1B)                    # dummy line period
        self.cmd(0x3B, 0x0B)                    # gate line width
        self.cmd(0x11, 0x03)                    # X and Y count up
        self.cmd(0x44, 0x00, 136 // 8 - 1)
        self.cmd(0x45, 0x00, 0x00, last, 0x00)
        self.cmd(0x2C, 0x70)                    # VCOM
        self.cmd(0x32, *LUT_SSD1608)
        self.cmd(0x3C, 0x01)                    # white border
        self.cmd(0x4E, 0x00)
        self.cmd(0x4F, 0x00, 0x00)
        for command, plane in ((0x24, black), (0x26, red)):
            self.cmd(command)
            self.data(plane)
        self.wait(5.0, "loading the picture")
        self.cmd(0x20)                          # refresh, then the chip powers down

    def _start_v4(self, picture: bytes) -> None:
        self.cmd(0x4D, 0x78)
        self.cmd(0x00, 0x0F, 0x29)              # panel setting
        self.cmd(0x01, 0x07, 0x00)              # power setting
        self.cmd(0x03, 0x10, 0x54, 0x44)        # power off sequence
        self.cmd(0x06, 0x0F, 0x0A, 0x2F, 0x25, 0x22, 0x2E, 0x21)  # booster soft start
        self.cmd(0x50, JD_CODES[WHITE] << 5 | 0x17)  # data interval, white border
        self.cmd(0x60, 0x02, 0x02)              # gate / source timing
        self.cmd(0x61, 0x00, 0x80, 0x00, 0xFA)  # 128 x 250
        self.cmd(0xE7, 0x1C)
        self.cmd(0xE3, 0x22)                    # power saving
        self.cmd(0xB6, 0x6F)
        self.cmd(0xB4, 0xD0)
        self.cmd(0xE9, 0x01)
        self.cmd(0x30, 0x08)                    # frame rate: dynamic
        self.cmd(0x10)
        self.data(picture)
        self.cmd(0x04)                          # power on
        time.sleep(0.01)
        self.wait(5.0, "powering on")
        self.cmd(0x12, 0x00)                    # refresh

    def close(self, wake: bool = False) -> None:
        """wake: leave the controller reset instead of asleep, so BUSY is driven
        and the next header scan sees the board."""
        if wake:
            self.lg.gpio_write(self.h, RST, 0)
            time.sleep(0.01)
            self.lg.gpio_write(self.h, RST, 1)
            time.sleep(0.01)
        _to_input(self.lg, self.h, DC, False)
        _to_input(self.lg, self.h, RST, True)
        _to_input(self.lg, self.h, BUSY, False)


def _open(version: int, lut: str):
    import lgpio as lg  # type: ignore

    from backend.services.leds import _gpiochip_candidates

    error: Exception | None = None
    for chip in _gpiochip_candidates():
        try:
            h = lg.gpiochip_open(chip)
        except Exception as exc:
            error = exc
            continue
        spi = None
        try:
            spi = KernelSpi()
            return Panel(lg, h, spi, version, lut)
        except Exception as exc:
            error = exc
            if spi is not None:
                spi.close()
            lg.gpiochip_close(h)
    raise PanelError(f"Could not open the e-paper: {error}")


# --- the picture -----------------------------------------------------------------


def _font(size: int, bold: bool = True):
    from PIL import ImageFont

    return ImageFont.truetype(str(FONT_DIR / ("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf")), size)


def _clip(draw, text: str, font, width: int) -> str:
    if draw.textlength(text, font=font) <= width:
        return text
    while text and draw.textlength(text + "…", font=font) > width:
        text = text[:-1]
    return text.rstrip() + "…"


def _wrap(draw, text: str, font, width: int) -> list[str]:
    lines: list[str] = []
    for word in text.split():
        joined = f"{lines[-1]} {word}" if lines else word
        if lines and draw.textlength(joined, font=font) <= width:
            lines[-1] = joined
        else:
            lines.append(word)
    return lines


def _block(draw, text: str, box: tuple[int, int, int, int], sizes: tuple[int, ...],
           ink: int = BLACK) -> None:
    """Text in a box at the largest size that fits; the smallest is cut."""
    x, y, w, h = box
    for size in sizes:
        font = _font(size)
        step = size + 3
        lines = _wrap(draw, text, font, w)
        room = max(1, h // step)
        fits = len(lines) <= room and all(draw.textlength(s, font=font) <= w for s in lines)
        if fits or size == sizes[-1]:
            if len(lines) > room:
                lines = lines[: room - 1] + [" ".join(lines[room - 1 :])]
            top = y + max(0, (h - step * len(lines)) // 2)
            for i, line in enumerate(lines):
                draw.text((x, top + i * step), _clip(draw, line, font, w), font=font, fill=ink)
            return


SAFE_LOGO = (".png", ".jpg", ".webp", ".ico", ".gif")  # what Pillow reads (no SVG)
LOGO_DIR = Path("/var/lib/audio-player/logos")
COVER_DIR = Path("/run/audio-player/covers")  # cover_art.py puts them there


LOGO_MAX_PIXELS = 2048 * 2048
HELPER_MEMORY = 384 * 1024 * 1024  # address space; the board has 512 MB


def _palette_image():
    from PIL import Image

    pal = Image.new("P", (1, 1))
    pal.putpalette([255, 255, 255, 0, 0, 0, 200, 0, 0, 240, 200, 0] + [0] * (252 * 3))
    return pal


# The e-paper versions of the logos, next to the originals: <hash>-<style>.png,
# an empty file when a style gives nothing. The number changes with the method.
VERSIONS_DIR = LOGO_DIR / "epaper"
VERSIONS_METHOD = 1


def version_path(name: str, style: str, yellow: bool = False) -> Path:
    """yellow: as the four-colour panel shows it, kept beside the others."""
    return VERSIONS_DIR / f"{Path(name).name.replace('.', '_')}-{style}{'-y' if yellow else ''}-{VERSIONS_METHOD}.png"


def make_versions(name: str, size: int = 64, yellow: bool = False) -> None:
    VERSIONS_DIR.mkdir(parents=True, exist_ok=True)
    for style in LOGO_STYLES:
        path = version_path(name, style, yellow)
        tile = _logo(name, size, style, yellow=yellow)
        tmp = path.with_suffix(".part")
        if tile is None:
            tmp.write_bytes(b"")
        else:
            tile.save(tmp, "PNG", optimize=True)
        os.replace(tmp, path)


LOGO_STYLES = ("auto", "flat", "photo", "mono", "invert")


def _open_logo(name: str, cover: bool = False):
    """The stored picture as RGBA, or None. Logos come from other people's
    websites. Pillow checks the size before it decodes, for the picture inside an
    .ico too (its directory can lie about it); over it is a warning, made an
    error here."""
    import warnings

    from PIL import Image

    path = (COVER_DIR if cover else LOGO_DIR) / Path(name).name
    if path.suffix not in SAFE_LOGO or not path.is_file():
        return None
    Image.MAX_IMAGE_PIXELS = LOGO_MAX_PIXELS
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path) as im:
            return im.convert("RGBA")


def _on_ground(im):
    """RGB on the ground the logo was made for: black under white artwork on a
    transparent picture, else white."""
    from PIL import Image

    alpha = im.getchannel("A")
    ground = "white"
    if alpha.getextrema()[0] < 128:
        small = im.resize((48, 48))
        seen = [v for v, a in zip(small.convert("L").getdata(), small.getchannel("A").getdata()) if a > 128]
        if seen and sum(seen) / len(seen) > 190:
            ground = "black"
    out = Image.new("RGB", im.size, ground)
    out.paste(im, (0, 0), im)
    return out


def _trim(im):
    """Without its empty margin (one plain colour all round), so the artwork
    fills the tile."""
    from PIL import Image, ImageChops

    corners = [im.getpixel(xy) for xy in ((0, 0), (im.width - 1, 0), (0, im.height - 1), (im.width - 1, im.height - 1))]
    if any(max(abs(a - b) for a, b in zip(c, corners[0])) > 12 for c in corners):
        return im, None
    diff = ImageChops.difference(im, Image.new("RGB", im.size, corners[0])).convert("L")
    box = diff.point(lambda v: 255 if v > 24 else 0).getbbox()
    if not box:
        return im, corners[0]
    pad = max(1, max(box[2] - box[0], box[3] - box[1]) // 16)
    return im.crop((max(0, box[0] - pad), max(0, box[1] - pad),
                    min(im.width, box[2] + pad), min(im.height, box[3] + pad))), corners[0]


def _reddish(r: int, g: int, b: int) -> bool:
    """Would you call it red? From orange over red to pink, strong enough."""
    top, low = max(r, g, b), min(r, g, b)
    if r != top or top < 90 or (top - low) < 0.45 * top:
        return False
    # Hue in degrees, red at 0: up to 30 towards yellow, 45 towards magenta.
    hue = 60 * (g - b) / (top - low)
    return -45 <= hue <= 30


def _yellowish(r: int, g: int, b: int) -> bool:
    """Would you call it yellow? From amber to lemon, bright and strong enough."""
    top, low = max(r, g, b), min(r, g, b)
    if b != low or top < 140 or (top - low) < 0.45 * top:
        return False
    hue = 60 * (g - b) / (top - low) if r == top else 60 * (2 + (b - r) / (top - low))
    return 30 < hue <= 70


def _pale_red(r: int, g: int, b: int) -> bool:
    return r > 200 and r == max(r, g, b) and r - min(g, b) > 24 and abs(g - b) < 0.5 * (r - min(g, b))


def _split(lum: list[int]) -> tuple[int, float, float]:
    """Otsu: the grey level that best parts dark from light, and both means."""
    hist = [0] * 256
    for v in lum:
        hist[v] += 1
    total, whole = len(lum), sum(i * n for i, n in enumerate(hist))
    best = (-1.0, 128, 0.0, 255.0)
    n0 = s0 = 0
    for t in range(255):
        n0 += hist[t]
        s0 += t * hist[t]
        if not n0 or n0 == total:
            continue
        m0, m1 = s0 / n0, (whole - s0) / (total - n0)
        spread = n0 * (total - n0) * (m1 - m0) ** 2
        if spread > best[0]:
            best = (spread, t, m0, m1)
    return best[1:]


def _logo(name: str, size: int, style: str = "auto", cover: bool = False, yellow: bool = False):
    """The station's logo as a size x size picture in the panel's colours, or None.

    What reads as red becomes red. The rest is cut into black and white at the
    level that parts it best; a photo gets dots instead (`auto` tells them apart).
    `flat` and `photo` force one or the other, `mono` uses no red, `invert`
    swaps black and white. `yellow`: the panel has that too."""
    from PIL import Image

    try:
        im = _open_logo(name, cover)
        if im is None:
            return None
        if cover:  # fills the square: a video's thumbnail loses its sides
            side = min(im.size)
            x, y = (im.width - side) // 2, (im.height - side) // 2
            im = im.crop((x, y, x + side, y + side))
        im.thumbnail((512, 512), Image.LANCZOS)
        im, plain = _trim(_on_ground(im))
        scale = min(size / im.width, size / im.height, 4)
        im = im.resize((max(1, round(im.width * scale)), max(1, round(im.height * scale))), Image.LANCZOS)
        tile = Image.new("RGB", (size, size), plain or im.getpixel((0, 0)))
        tile.paste(im, ((size - im.width) // 2, (size - im.height) // 2))

        rgb = list(tile.getdata())
        grey = list(tile.convert("L").getdata())
        red = [style != "mono" and _reddish(*c) for c in rgb]
        gold = [yellow and style != "mono" and not is_red and _yellowish(*c) for c, is_red in zip(rgb, red)]
        rest = [v for v, a, b in zip(grey, red, gold) if not (a or b)]
        cut, dark, light = _split(rest) if rest else (128, 0.0, 255.0)
        near = sum(min(abs(v - dark), abs(v - light)) < 32 for v in rest)
        if light - dark < 60:  # one tone and its soft edges: nothing to part
            cut = 128
            near = len(rest)
        if rest and (style == "photo" or (style == "auto" and near < 0.62 * len(rest))):
            low, high = sorted(rest)[len(rest) // 50], sorted(rest)[-1 - len(rest) // 50]
            span = max(1, high - low)
            tone = Image.new("L", tile.size)
            tone.putdata([max(0, min(255, (v - low) * 255 // span)) for v in grey])
            white = [v > 0 for v in tone.convert("1").getdata()]
        else:
            # The soft edge between red and white is pale red: white, never black.
            white = [v > cut or (style != "mono" and _pale_red(*c)) for v, c in zip(grey, rgb)]
        if style == "invert":
            white = [not w for w in white]
        px = [RED if r else YELLOW if y else WHITE if w else BLACK for r, y, w in zip(red, gold, white)]
        if len(set(px)) < 2:
            return None  # one flat square says nothing: the initials do
        out = _palette_image().resize((size, size))
        out.putdata(px)
        return out
    except Exception:  # a broken picture file: the initials stand in
        return None


def _initials(text: str) -> str:
    words = [w for w in "".join(c if c.isalnum() else " " for c in text).split() if w]
    if not words:
        return "S"
    return (words[0][:2] if len(words) == 1 else words[0][0] + words[1][0]).upper()


def _bars(draw, x: int, bottom: int, width: int, height: int, seed: str, ink: int,
          yellow: bool = False) -> None:
    """SAFYDO's meter as a signature: a pattern of its own for every station."""
    import hashlib

    n = width // 5
    noise = hashlib.sha256(seed.encode()).digest() * (n // 32 + 1)
    for i in range(n):
        # A swell across the strip with the station's own noise on top.
        level = 0.25 + 0.75 * noise[i] / 255
        cells = max(1, round(level * height / 3))
        for c in range(cells):
            y = bottom - 3 * c
            part = c * 3 / height
            fill = RED if part >= 0.66 else YELLOW if yellow and part >= 0.4 else ink
            draw.rectangle((x + i * 5, y - 1, x + i * 5 + 3, y), fill=fill)


def _chips(draw, x: int, y: int, right: int, chips: list[str], ink: int, paper: int) -> None:
    """The first chip is red, the rest outlined; one that doesn't fit is left out."""
    font = _font(11)
    for i, text in enumerate(chips):
        text = _clip(draw, text, font, 96)
        w = int(draw.textlength(text, font=font)) + 11
        if x + w > right:
            continue
        box = (x, y, x + w, y + 16)
        if i == 0:
            draw.rounded_rectangle(box, 4, fill=RED)
        else:
            draw.rounded_rectangle(box, 4, fill=paper, outline=ink)
        draw.text((x + 6, y + 8), text, font=font, fill=WHITE if i == 0 else ink, anchor="lm")
        x += w + 5


def _cover_card(img, draw, pic: dict, art, ink: int) -> None:
    """Cover art at nearly full height, the text in a column beside it."""
    W, H = img.size
    side = art.width
    img.paste(art, (8, 8))
    draw.rectangle((7, 7, 8 + side, 8 + side), outline=ink)
    left, bottom = side + 17, 8 + side
    room = W - left - 5
    small = _font(11, bold=False)

    def line(text: str, y: int, font, fill: int) -> None:
        draw.text((left, y), _clip(draw, text, font, room), font=font, fill=fill, anchor="lm")

    line(str(pic.get("kind") or ""), 13, _font(11), RED)
    chips = [str(c) for c in pic.get("chips") or [] if c]
    y = bottom - 5
    # Two short lines: "912 kbps" under "FLAC · 44.1 kHz".
    two = [chips[:1] + chips[2:], chips[1:2]] if len(chips) > 2 else [chips]
    for part in reversed(two):
        if part:
            line(" · ".join(part), y, small, ink)
            y -= 13
    draw.line((left, y + 4, W - 7, y + 4), fill=RED)
    end = y + 1
    sub = str(pic.get("sub") or "")
    if sub:
        line(sub, end - 7, small, ink)
        end -= 15
    _block(draw, str(pic.get("head") or "SAFYDO"), (left, 21, room, end - 21), (22, 18, 15, 13, 11), ink)


def render(pic: dict, version: int = 3):
    """A 'P' image of the panel's size, colours 0 white, 1 black, 2 red, 3 yellow
    (3 only on a panel that has it).

    pic: kind (small red line), head (the big one), sub, chips, tile (text in the
    red square), logo (file name), cover (file name in COVER_DIR, wins), foot, idle, layout day | night."""
    from PIL import Image, ImageDraw

    W, H = SIZES[version]
    yellow = version in FOUR_COLOUR
    night = pic.get("layout") == "night"
    ink, paper = (WHITE, BLACK) if night else (BLACK, WHITE)
    img = Image.new("P", (W, H), paper)
    img.putpalette(_palette_image().getpalette())
    draw = ImageDraw.Draw(img)
    draw.fontmode = "1"  # no grey edges: the panel has none
    head = str(pic.get("head") or "SAFYDO")
    foot = str(pic.get("foot") or "")
    small = _font(11, bold=False)

    if pic.get("idle"):
        _bars(draw, 8, H - 26, W - 14, H - 72, "SAFYDO", ink, yellow)
        draw.text((8, 22), "SAFYDO", font=_font(30), fill=ink, anchor="lm")
        draw.text((W - 8, 24), "ready to play", font=small, fill=RED, anchor="rm")
        draw.rectangle((0, H - 18, W, H), fill=RED)
        draw.text((W // 2, H - 9), _clip(draw, foot, _font(11), W - 16), font=_font(11), fill=WHITE, anchor="mm")
        return img

    if pic.get("cover"):
        side = H - 16
        art = _logo(str(pic["cover"]), side, "photo", cover=True, yellow=yellow)
        if art is not None:
            _cover_card(img, draw, pic, art, ink)
            return img

    big = H > 110
    side = 64 if big else 50
    tile = _logo(str(pic.get("logo") or ""), side, str(pic.get("logo_style") or "auto"), yellow=yellow)
    if tile is not None:
        img.paste(tile, (8, 8))
        draw.rectangle((7, 7, 8 + side, 8 + side), outline=ink)
    else:
        draw.rounded_rectangle((7, 7, 8 + side, 8 + side), 6, fill=RED)
        text = str(pic.get("tile") or _initials(head))
        for size in (34, 28, 22, 18, 14):
            font = _font(size)
            if draw.textlength(text, font=font) <= side - 8:
                break
        draw.text((8 + side // 2, 8 + side // 2), text, font=font, fill=WHITE, anchor="mm")

    left = side + 18
    room = W - left - 6
    draw.text((left, 13), _clip(draw, str(pic.get("kind") or ""), _font(11), room), font=_font(11), fill=RED, anchor="lm")
    sub = str(pic.get("sub") or "")
    bottom = 8 + side
    _block(draw, head, (left, 21, room, bottom - 21 - (15 if sub else 0)), (30, 26, 22, 18, 15, 13, 11), ink)
    if sub:
        draw.text((left, bottom - 6), _clip(draw, sub, small, room), font=small, fill=ink, anchor="lm")

    chips = [str(c) for c in pic.get("chips") or [] if c]
    _chips(draw, 7, bottom + 7, W - 6, chips, ink, paper)
    strip = H - (bottom + 27)
    name_w = int(draw.textlength(foot, font=small))
    if strip >= 9:
        _bars(draw, 8, H - 5, W - 24 - name_w, strip - 3, head, ink, yellow)
    draw.text((W - 7, H - 9), foot, font=small, fill=ink, anchor="rm")
    return img


def rows(img) -> list[bytes]:
    raw, (w, h) = img.tobytes(), img.size
    return [raw[y * w : (y + 1) * w] for y in range(h)]


# --- helper process ----------------------------------------------------------------


def _draw(job: dict) -> dict:
    version = int(job["version"])
    lut = job.get("lut") if job.get("lut") in LUTS else "red"
    blank = bool(job.get("blank"))
    pixels = [bytes(SIZES[version][0])] * SIZES[version][1] if blank else rows(render(job.get("picture") or {}, version))
    turn = int(job.get("rotation") or 0)
    planes = (pack_four(pixels, version, turn),) if version in FOUR_COLOUR else pack(pixels, version, turn)
    try:
        USED_MARK.parent.mkdir(parents=True, exist_ok=True)
        USED_MARK.touch()
    except OSError:
        pass
    panel = _open(version, lut)
    try:
        return {"ok": True, "seconds": round(panel.show(*planes), 1)}
    finally:
        panel.close(wake=blank)
        panel.spi.close()
        panel.lg.gpiochip_close(panel.h)


if __name__ == "__main__":  # sudo python3 -m backend.services.inky_panel probe|draw|png FILE
    what = sys.argv[1] if len(sys.argv) > 1 else "probe"
    if what in ("draw", "logo"):
        import resource

        resource.setrlimit(resource.RLIMIT_AS, (HELPER_MEMORY, HELPER_MEMORY))
    if what == "logo":
        make_versions(sys.argv[2], yellow="yellow" in sys.argv[3:])
    elif what == "draw":
        try:
            print(json.dumps(_draw(json.load(sys.stdin))))
        except Exception as exc:  # noqa: BLE001 — the backend shows it
            print(json.dumps({"ok": False, "error": str(exc) or type(exc).__name__}))
    elif what == "png":
        render(json.load(sys.stdin), int((sys.argv + ["3"])[3])).convert("RGB").save(sys.argv[2])
    else:
        print(json.dumps(probe(may_reset=USED_MARK.exists())))
