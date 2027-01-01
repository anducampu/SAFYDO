"""Pimoroni 5x5 RGB Matrix breakout (IS31FL3731) as a VU meter.

Wiring (docs/rgb-matrix.md): the breakout's 5 pins sit straight on header
pins 1-9: 2-6V -> pin 1 (3.3 V, never 5 V: the breakout's I2C pull-ups go to
its supply, and 5 V on GPIO 2/3 damages the Pi), SDA -> pin 3 (GPIO 2),
SCL -> pin 5 (GPIO 3), INT -> pin 7 (GPIO 4, left an input), GND -> pin 9.
Address 0x74 only: the alternative 0x77 (a cut trace) is shared with common
sensors (BMP280/BME280), so SAFYDO never writes there.

How it fits the header rules (gpio_boards.py): it is detectable (a one-byte
read at 0x74, which changes nothing in the chip) and uses the I2C pins plus
GPIO 4 (its INT), so it never runs with the FM transmitter. It is offered only
when no tuner and no HAT answered (owner's rule), never with the Blinkt.

I2C: switched on live with `dtparam i2c_arm=on` (no reboot; verified on the
3 A+ 2026-12-21), plus a SAFYDO LEDMATRIX block in config.txt so it is there
at boot. Off: the block goes; the live overlay is removed when nothing else
uses I2C.

Power: 25 RGB LEDs, 75 channels. Every frame passes `limit_power`, which
scales the whole frame down when its estimated draw would pass
CURRENT_CAP_MA, so no layout or brightness can overload the 3.3 V pins.

The vendor's map and setup are from pimoroni/rgbmatrix5x5-python (MIT).
"""

from __future__ import annotations

import fcntl
import os
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

ADDRESS = 0x74
I2C_BUS = 1
I2C_SLAVE = 0x0703
WIDTH = HEIGHT = 5

LAYOUTS = ("bars", "bands", "history", "pulse")
LAYOUT_LABELS = {
    "bars": "Stereo bars",
    "bands": "5-band mono",
    "history": "Level history",
    "pulse": "Centre pulse",
}
ROTATIONS = (0, 90, 180, 270)


def rotate(px, degrees: int):
    """Turn a 5x5 frame clockwise by 0/90/180/270, for a matrix mounted turned."""
    turns = (degrees // 90) % 4
    for _ in range(turns):
        px = [[px[HEIGHT - 1 - x][y] for x in range(WIDTH)] for y in range(HEIGHT)]
    return px

# Registers (IS31FL3731 datasheet; same names as the vendor driver).
_BANK = 0xFD
_CONFIG_BANK = 0x0B
_MODE = 0x00
_FRAME = 0x01
_AUDIOSYNC = 0x06
_SHUTDOWN = 0x0A
_COLOR_OFFSET = 0x24
_ENABLE_PATTERN = bytes((
    0b00000000, 0b10000111, 0b00111110, 0b00111110, 0b00111111, 0b10111110,
    0b00000111, 0b10000110, 0b00110000, 0b00000000, 0b00111111, 0b10001110,
    0b00111111, 0b10001110, 0b01111111, 0b11111110, 0b01111111, 0b00000000,
))

# Buffer index -> (red, green, blue) PWM register offsets, from the vendor's
# RGBMatrix5x5._pixel_addr. The buffer runs column by column, every other
# column bottom-up (see _buf_index).
_LOOKUP = (
    (118, 69, 85), (117, 68, 101), (116, 84, 100), (115, 83, 99), (114, 82, 98),
    (113, 81, 97), (112, 80, 96), (134, 21, 37), (133, 20, 36), (132, 19, 35),
    (131, 18, 34), (130, 17, 50), (129, 33, 49), (128, 32, 48), (127, 47, 63),
    (121, 41, 57), (122, 25, 58), (123, 26, 42), (124, 27, 43), (125, 28, 44),
    (126, 29, 45), (15, 95, 111), (8, 89, 105), (9, 90, 106), (10, 91, 107),
)

# The vendor's gamma table (rgbmatrix5x5-python, MIT).
GAMMA = (
    0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
    0, 0, 0, 0, 0, 0, 1, 1, 1, 1, 1, 1, 1, 2, 2, 2,
    2, 2, 2, 3, 3, 3, 3, 3, 4, 4, 4, 4, 5, 5, 5, 5,
    6, 6, 6, 7, 7, 7, 8, 8, 8, 9, 9, 9, 10, 10, 11, 11,
    11, 12, 12, 13, 13, 13, 14, 14, 15, 15, 16, 16, 17, 17, 18, 18,
    19, 19, 20, 21, 21, 22, 22, 23, 23, 24, 25, 25, 26, 27, 27, 28,
    29, 29, 30, 31, 31, 32, 33, 34, 34, 35, 36, 37, 37, 38, 39, 40,
    40, 41, 42, 43, 44, 45, 46, 46, 47, 48, 49, 50, 51, 52, 53, 54,
    55, 56, 57, 58, 59, 60, 61, 62, 63, 64, 65, 66, 67, 68, 69, 70,
    71, 72, 73, 74, 76, 77, 78, 79, 80, 81, 83, 84, 85, 86, 88, 89,
    90, 91, 93, 94, 95, 96, 98, 99, 100, 102, 103, 104, 106, 107, 109, 110,
    111, 113, 114, 116, 117, 119, 120, 121, 123, 124, 126, 128, 129, 131, 132, 134,
    135, 137, 138, 140, 142, 143, 145, 146, 148, 150, 151, 153, 155, 157, 158, 160,
    162, 163, 165, 167, 169, 170, 172, 174, 176, 178, 179, 181, 183, 185, 187, 189,
    191, 193, 194, 196, 198, 200, 202, 204, 206, 208, 210, 212, 214, 216, 218, 220,
    222, 224, 227, 229, 231, 233, 235, 237, 239, 241, 244, 246, 248, 250, 252, 255,
)

# Power estimate: the chip drives each lit channel at its constant current
# (~ 20 mA at Pimoroni's Rext) scanned across 9 rows, so one channel at full PWM
# averages ~ 20/9 mA. Cap the frame's sum so the matrix stays within budget.
MA_PER_CHANNEL_FULL = 20.0 / 9.0
CURRENT_CAP_MA = 120.0
IDLE_MA = 10.0


def _buf_index(x: int, y: int) -> int:
    """(x, y) from the top-left -> the vendor buffer index."""
    if x % 2 == 1:
        y = 4 - y
    return y + x * 5


def estimate_ma(pwm: bytes | list[int]) -> float:
    return IDLE_MA + sum(pwm) / 255.0 * MA_PER_CHANNEL_FULL


def limit_power(pwm: list[int], cap_ma: float = CURRENT_CAP_MA) -> list[int]:
    """Scale a 144-byte PWM frame down so its estimated draw stays under cap."""
    budget = (cap_ma - IDLE_MA) / MA_PER_CHANNEL_FULL * 255.0
    total = sum(pwm)
    if total <= budget:
        return pwm
    k = budget / total
    return [int(v * k) for v in pwm]


def to_pwm(pixels: list[list[tuple[int, int, int]]], brightness: float) -> list[int]:
    """5x5 rows of (r, g, b) -> the chip's 144 PWM bytes, gamma + brightness +
    power cap applied."""
    out = [0] * 144
    b = max(0.0, min(1.0, brightness))
    for y in range(HEIGHT):
        for x in range(WIDTH):
            r, g, bl = pixels[y][x]
            ir, ig, ib = _LOOKUP[_buf_index(x, y)]
            out[ir] = GAMMA[int(max(0, min(255, r)) * b)]
            out[ig] = GAMMA[int(max(0, min(255, g)) * b)]
            out[ib] = GAMMA[int(max(0, min(255, bl)) * b)]
    return limit_power(out)


# --- layouts -----------------------------------------------------------------

GREEN = (0, 220, 60)
LIME = (150, 220, 0)
AMBER = (255, 140, 0)
RED = (255, 20, 0)
PEAK = (200, 200, 255)
# Row colour from the bottom (row 4) up to the top (row 0).
_ROW_COLOURS = (RED, AMBER, LIME, GREEN, GREEN)


def _scale(c: tuple[int, int, int], f: float) -> tuple[int, int, int]:
    f = max(0.0, min(1.0, f))
    return (round(c[0] * f), round(c[1] * f), round(c[2] * f))


def _blank() -> list[list[tuple[int, int, int]]]:
    return [[(0, 0, 0)] * WIDTH for _ in range(HEIGHT)]


def _fill_column(px, x: int, level: float) -> None:
    """Fill column x bottom-up to `level` (0..1); the top pixel dims with the
    fraction, so the bar moves smoothly between rows."""
    lit = max(0.0, min(1.0, level)) * HEIGHT
    for n in range(HEIGHT):  # n = rows from the bottom
        y = HEIGHT - 1 - n
        if n + 1 <= lit:
            px[y][x] = _ROW_COLOURS[y]
        elif n < lit:
            px[y][x] = _scale(_ROW_COLOURS[y], lit - n)


class Renderer:
    """Levels in, 5x5 pixels out. Keeps the state a layout needs (peaks, the
    history), so one instance per running matrix."""

    PEAK_HOLD_S = 0.8
    PEAK_FALL_PER_S = 1.5
    HISTORY_STEP_S = 0.12

    def __init__(self) -> None:
        self._peaks = [0.0, 0.0]
        self._peak_at = [0.0, 0.0]
        self._band_peaks = [0.0] * WIDTH
        self._band_peak_at = [0.0] * WIDTH
        self._last = time.monotonic()
        self._history = [0.0] * WIDTH
        self._history_at = 0.0
        self._history_max = 0.0

    def render(self, layout: str, levels: list[float], now: float | None = None, bands: list[float] | None = None):
        now = time.monotonic() if now is None else now
        left = max(0.0, min(1.0, levels[0] if levels else 0.0))
        right = max(0.0, min(1.0, levels[1] if len(levels) > 1 else left))
        dt = max(0.0, min(0.5, now - self._last))
        self._last = now
        self._track_peaks((left, right), now, dt)
        if layout == "bands":
            return self._bands_frame(bands or [0.0] * WIDTH, now, dt)
        if layout == "history":
            return self._history_frame(max(left, right), now)
        if layout == "pulse":
            return self._pulse_frame(left, right)
        return self._bars_frame(left, right)

    def _track_peaks(self, lv, now: float, dt: float) -> None:
        for i, v in enumerate(lv):
            if v >= self._peaks[i]:
                self._peaks[i], self._peak_at[i] = v, now
            elif now - self._peak_at[i] > self.PEAK_HOLD_S:
                self._peaks[i] = max(v, self._peaks[i] - self.PEAK_FALL_PER_S * dt)

    def _bars_frame(self, left: float, right: float):
        """Left in columns 0-1, right in 3-4, bottom-up; the middle column is a
        dim peak marker per channel (L lower half of the dot's row, R upper)."""
        px = _blank()
        for x in (0, 1):
            _fill_column(px, x, left)
        for x in (3, 4):
            _fill_column(px, x, right)
        for i, cols in ((0, (0, 1)), (1, (3, 4))):
            peak = self._peaks[i]
            if peak > 0.05:
                row = HEIGHT - 1 - min(HEIGHT - 1, int(peak * HEIGHT - 1e-9))
                for x in cols:
                    if px[row][x] == (0, 0, 0):
                        px[row][x] = _scale(PEAK, 0.5)
        return px

    def _bands_frame(self, bands: list[float], now: float, dt: float):
        """Five frequency bands of the mono mix, bass on the left, each a bar
        with its own peak dot."""
        px = _blank()
        for x in range(WIDTH):
            v = max(0.0, min(1.0, bands[x] if x < len(bands) else 0.0))
            _fill_column(px, x, v)
            if v >= self._band_peaks[x]:
                self._band_peaks[x], self._band_peak_at[x] = v, now
            elif now - self._band_peak_at[x] > self.PEAK_HOLD_S:
                self._band_peaks[x] = max(v, self._band_peaks[x] - self.PEAK_FALL_PER_S * dt)
            peak = self._band_peaks[x]
            if peak > 0.05:
                row = HEIGHT - 1 - min(HEIGHT - 1, int(peak * HEIGHT - 1e-9))
                if px[row][x] == (0, 0, 0):
                    px[row][x] = _scale(PEAK, 0.5)
        return px

    def _history_frame(self, level: float, now: float):
        """Five time slices, newest on the right, each a bar. Steps every
        HISTORY_STEP_S, keeping the loudest level seen in the step."""
        self._history_max = max(self._history_max, level)
        if now - self._history_at >= self.HISTORY_STEP_S:
            self._history_at = now
            self._history = self._history[1:] + [self._history_max]
            self._history_max = level
        px = _blank()
        for x, v in enumerate(self._history):
            _fill_column(px, x, v)
        return px

    def _pulse_frame(self, left: float, right: float):
        """Rings from the centre: centre, the 3x3 ring, the outer ring. The
        left half follows the left channel, the right half the right; the
        middle column takes the louder."""
        px = _blank()
        for y in range(HEIGHT):
            for x in range(WIDTH):
                ring = max(abs(x - 2), abs(y - 2))  # 0, 1, 2
                level = left if x < 2 else right if x > 2 else max(left, right)
                lit = level * 3.0 - ring
                if lit <= 0:
                    continue
                colour = (GREEN, AMBER, RED)[ring]
                px[y][x] = _scale(colour, min(1.0, lit))
        return px


# --- the chip ------------------------------------------------------------------


class MatrixError(OSError):
    pass


class Matrix:
    """The IS31FL3731 through /dev/i2c-1. Open, use and close on one thread."""

    def __init__(self, bus: int = I2C_BUS, address: int = ADDRESS) -> None:
        path = f"/dev/i2c-{bus}"
        if not os.path.exists(path):
            subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
        self._fd = os.open(path, os.O_RDWR)
        try:
            fcntl.ioctl(self._fd, I2C_SLAVE, address)
        except OSError:
            os.close(self._fd)
            raise
        self._frame = 0
        self._last: list[int] | None = None
        self._setup()

    def _w(self, *data: int) -> None:
        os.write(self._fd, bytes(data))

    def _reg(self, bank: int, reg: int, value: int) -> None:
        self._w(_BANK, bank)
        self._w(reg, value)

    def _setup(self) -> None:
        self._reg(_CONFIG_BANK, _SHUTDOWN, 0)
        time.sleep(0.001)
        self._reg(_CONFIG_BANK, _SHUTDOWN, 1)
        self._reg(_CONFIG_BANK, _MODE, 0)       # picture mode
        self._reg(_CONFIG_BANK, _AUDIOSYNC, 0)
        for frame in (1, 0):
            self._w(_BANK, frame)
            os.write(self._fd, bytes((0x00,)) + _ENABLE_PATTERN)
            os.write(self._fd, bytes((_COLOR_OFFSET,)) + bytes(144))
        self._reg(_CONFIG_BANK, _FRAME, 0)

    def show(self, pwm: list[int]) -> bool:
        """Write a frame into the hidden buffer, then flip to it. Skips a frame
        equal to the last one. True when something was written."""
        if pwm == self._last:
            return False
        nxt = 1 - self._frame
        self._w(_BANK, nxt)
        os.write(self._fd, bytes((_COLOR_OFFSET,)) + bytes(pwm))
        self._reg(_CONFIG_BANK, _FRAME, nxt)
        self._frame = nxt
        self._last = list(pwm)
        return True

    def off(self) -> None:
        """Blank, then software shutdown (the chip's lowest-power state)."""
        try:
            self.show([0] * 144)
            self._reg(_CONFIG_BANK, _SHUTDOWN, 0)
        except OSError:
            pass

    def close(self) -> None:
        self.off()
        try:
            os.close(self._fd)
        except OSError:
            pass


# --- detection -------------------------------------------------------------------


def i2c_kernel_bus_present(bus: int = I2C_BUS) -> bool:
    return Path(f"/sys/bus/i2c/devices/i2c-{bus}").exists()


def _kernel_ack(address: int = ADDRESS) -> bool | None:
    path = f"/dev/i2c-{I2C_BUS}"
    if not os.path.exists(path):
        subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
    try:
        fd = os.open(path, os.O_RDWR)
    except OSError:
        return None
    try:
        try:
            fcntl.ioctl(fd, I2C_SLAVE, address)
        except OSError:
            return None  # a kernel driver owns that address: not ours to ask
        try:
            os.read(fd, 1)
            return True
        except OSError:
            return False
    finally:
        os.close(fd)


def _bitbang_ack(address: int = ADDRESS) -> bool | None:
    """With the I2C driver off: GPIO 2/3 by hand, open drain (released = the
    Pi's own 1.8k pull-ups), one address byte with the read bit, one byte read
    and NAKed. Nothing is written to the chip."""
    try:
        import lgpio  # type: ignore
    except Exception:
        return None
    from backend.services.leds import _gpiochip_candidates
    from backend.services.si4705 import _BitBangBus

    for chipno in _gpiochip_candidates():
        try:
            h = lgpio.gpiochip_open(chipno)
        except Exception:
            continue
        bb = None
        try:
            bb = _BitBangBus(lgpio, h, address=address)
            if bb._sda() == 0 or lgpio.gpio_read(h, 3) == 0:
                return None  # a line held low: not an idle bus, don't touch it
            time.sleep(0.002)
            return bb.ack()
        except Exception:
            continue
        finally:
            if bb is not None:
                bb.release()
            lgpio.gpiochip_close(h)
    return None


def probe() -> bool | None:
    """Does anything answer at 0x74? True / False, None when we couldn't ask."""
    if i2c_kernel_bus_present():
        return _kernel_ack()
    return _bitbang_ack()


# --- config.txt + live I2C -----------------------------------------------------

CONFIG_TXT = ("/boot/firmware/config.txt", "/boot/config.txt")


def _block(name: str) -> tuple[str, str, str]:
    """(first line, last line, whole block) that turns I2C on for a board. The
    LCD plate (lcdplate.py) has one of its own."""
    begin, end = f"# BEGIN SAFYDO {name}", f"# END SAFYDO {name}"
    return begin, end, f"{begin}\n[all]\ndtparam=i2c_arm=on\n{end}\n"


BEGIN, END, BLOCK = _block("LEDMATRIX")


def _without_block(text: str, name: str) -> str:
    begin, end, _ = _block(name)
    return re.sub(rf"(?ms)^{re.escape(begin)}\n.*?^{re.escape(end)}\n?", "", text)


def _config_path() -> str | None:
    for p in CONFIG_TXT:
        if os.path.exists(p):
            return p
    return None


def boot_block_present(path: str | None = None, name: str = "LEDMATRIX") -> bool:
    path = path or _config_path()
    if not path:
        return False
    try:
        return _block(name)[0] in Path(path).read_text(errors="replace").splitlines()
    except OSError:
        return False


def set_boot_block(on: bool, path: str | None = None, name: str = "LEDMATRIX") -> None:
    """Add or remove the block. config.txt is on FAT: write a copy, sync,
    rename, sync, so a power cut leaves the old file or the new one."""
    path = path or _config_path()
    if not path:
        raise OSError("config.txt not found")
    text = Path(path).read_text(errors="replace")
    new = _without_block(text, name)
    if on:
        if new and not new.endswith("\n"):
            new += "\n"
        new += _block(name)[2]
    if new == text:
        return
    tmp = f"{path}.new"
    with open(tmp, "w") as fh:
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.sync()


def _other_i2c_users(path: str | None = None, name: str = "LEDMATRIX") -> bool:
    """Anything else in config.txt that turns I2C on (the Si4705 block, a
    hand-made line): then the live bus stays when this board goes."""
    path = path or _config_path()
    if not path:
        return True
    try:
        body = _without_block(Path(path).read_text(errors="replace"), name)
    except OSError:
        return True
    return any(
        ln.strip().startswith("dtparam=i2c_arm=on") or ln.strip().startswith("dtparam=i2c=on")
        for ln in body.splitlines()
        if not ln.lstrip().startswith("#")
    )


def live_i2c(on: bool, name: str = "LEDMATRIX") -> bool:
    """Switch the I2C driver on GPIO 2/3 now. Returns whether the bus is there
    afterwards. Off only removes the overlay SAFYDO loaded at runtime."""
    if on:
        if not i2c_kernel_bus_present():
            subprocess.run(["dtparam", "i2c_arm=on"], capture_output=True, timeout=20, check=False)
            for _ in range(20):
                if i2c_kernel_bus_present():
                    break
                time.sleep(0.1)
        subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
        return i2c_kernel_bus_present()
    if _other_i2c_users(name=name):
        return i2c_kernel_bus_present()
    try:
        out = subprocess.run(["dtoverlay", "-l"], capture_output=True, text=True, timeout=10, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return i2c_kernel_bus_present()
    for line in out.splitlines():
        m = re.match(r"\s*(\d+):\s+dtparam\s+i2c_arm=on", line)
        if m:
            subprocess.run(["dtoverlay", "-r", m.group(1)], capture_output=True, timeout=20, check=False)
            break
    return i2c_kernel_bus_present()


# --- service ---------------------------------------------------------------------


class LedMatrixService:
    """Settings, detection and the on/off switch. The frames are drawn by the
    backend's worker thread (main.py), which owns the Matrix."""

    def __init__(self, cfg_get: Callable[[str], object], cfg_set: Callable[[str, str], None]) -> None:
        self._get = cfg_get
        self._set = cfg_set
        self.fitted: bool | None = None   # last probe: True / False / None (not asked)
        self.missing = False
        self.retired: str | None = None
        self.running = False              # the worker holds the chip
        self.error = ""
        self.frames = 0
        self._lock = threading.Lock()

    def enabled(self) -> bool:
        return str(self._get("ledmatrix.enabled") or "false").lower() in ("true", "1", "yes")

    def settings(self) -> dict:
        layout = str(self._get("ledmatrix.layout") or "bars")
        try:
            brightness = float(self._get("ledmatrix.brightness") or 0.4)
        except (TypeError, ValueError):
            brightness = 0.4
        try:
            rotation = int(str(self._get("ledmatrix.rotation") or 0))
        except ValueError:
            rotation = 0
        return {
            "enabled": self.enabled(),
            "layout": layout if layout in LAYOUTS else "bars",
            "brightness": max(0.02, min(1.0, brightness)),
            "rotation": rotation if rotation in ROTATIONS else 0,
        }

    def state(self) -> dict:
        return {
            **self.settings(),
            "fitted": self.fitted,
            "running": self.running,
            "error": self.error,
            "layouts": [{"id": k, "label": LAYOUT_LABELS[k]} for k in LAYOUTS],
            "rotations": list(ROTATIONS),
            "address": f"0x{ADDRESS:02x}",
            "current_cap_ma": CURRENT_CAP_MA,
            "i2c_live": i2c_kernel_bus_present(),
            "boot_block": boot_block_present(),
        }

    def detect(self, header_clear: bool) -> bool | None:
        """Ask at 0x74. Stands down while the worker drives the chip (its
        health then says whether it answers), and on a header something else
        answered on (fitted None)."""
        with self._lock:
            if self.running:
                return self.fitted
            if not header_clear:
                self.fitted = None
                return None
            found = None
            for _ in range(3 if self.enabled() else 1):
                found = probe()
                if found:
                    break
                time.sleep(0.05)
            self.fitted = found
            self.missing = bool(self.enabled() and found is False)
            return found

    def retire_missing(self) -> str | None:
        """Switched on but nothing answers (taken off): switch the option off
        and drop the config.txt block, so I2C is free after the next reboot."""
        if not self.missing:
            return None
        self._set("ledmatrix.enabled", "false")
        set_boot_block(False)
        self.missing = False
        self.retired = "ledmatrix"
        print("ledmatrix: switched off, nothing answers at 0x74", flush=True)
        return "ledmatrix"

    def update(self, changes: dict) -> None:
        """Layout, brightness, rotation; validated before anything is written."""
        rotation = changes.get("rotation")
        if rotation is not None:
            try:
                rotation = int(rotation)
            except (TypeError, ValueError) as exc:
                raise ValueError("rotation must be 0, 90, 180 or 270") from exc
            if rotation not in ROTATIONS:
                raise ValueError("rotation must be 0, 90, 180 or 270")
        layout = changes.get("layout")
        if layout is not None and layout not in LAYOUTS:
            raise ValueError(f"layout must be one of {', '.join(LAYOUTS)}")
        brightness = changes.get("brightness")
        if brightness is not None:
            try:
                brightness = float(brightness)
            except (TypeError, ValueError) as exc:
                raise ValueError("brightness must be a number") from exc
            if not 0.02 <= brightness <= 1.0:
                raise ValueError("brightness must be between 0.02 and 1")
        if layout is not None:
            self._set("ledmatrix.layout", layout)
        if brightness is not None:
            self._set("ledmatrix.brightness", str(round(brightness, 3)))
        if rotation is not None:
            self._set("ledmatrix.rotation", str(rotation))

    def switch(self, on: bool) -> None:
        """On: I2C live now and in config.txt for the next boot, then the
        option (the worker picks it up). Off: the option first (the worker
        blanks and releases the chip), then I2C goes when nothing else uses it."""
        if on:
            set_boot_block(True)
            if not live_i2c(True):
                raise RuntimeError("I2C did not come up (dtparam i2c_arm=on). Reboot to finish")
            self._set("ledmatrix.enabled", "true")
            return
        self._set("ledmatrix.enabled", "false")
        for _ in range(30):  # the worker lets go within ~0.3 s
            if not self.running:
                break
            time.sleep(0.05)
        set_boot_block(False)
        live_i2c(False)

