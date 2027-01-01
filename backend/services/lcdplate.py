"""16x2 LCD plate with five buttons and an RGB LED (docs/lcd-plate.md).

The Chinese "I2C 16x2 LCD Pi Plate with KeyPad and RGB LED" is a copy of
Adafruit's 1110/1109 plate: an MCP23017 expander at I2C 0x20 drives an HD44780
display, reads the buttons and switches the LED. It uses GPIO 2/3 only.

    GPA0 Select  GPA1 Right  GPA2 Down  GPA3 Up  GPA4 Left   (pressed = low)
    GPA5 display backlight on the Chinese plate (low = on; nothing on Adafruit's)
    GPA6 red  GPA7 blue  GPB0 green                          (low = on)
         (Adafruit's own: GPA7 green, GPB0 blue; seen on a real Chinese one 2026-12-23)
    GPB1..4 = LCD D7..D4   GPB5 E   GPB6 R/W   GPB7 RS

On Adafruit's plate red, green and blue ARE the backlight; the Chinese one has a
separate LED (setting `lcdplate.plate`: led | rgb). The expander has no PWM, so
backlight and LED are on or off only. The trimmer is the display's contrast.

Detection only reads: 22 bytes from 0x20 are the MCP23017's whole register file,
wherever its pointer stands, and leave the pointer where it was. Other chips
that live at 0x20 (PCF8574) repeat one byte. Nothing is written until the owner
switches the plate on.

Pins from Adafruit_Python_CharLCD (MIT); GPA5 from ZeroPhone's ZPUI driver.
"""

from __future__ import annotations

import fcntl
import os
import queue
import subprocess
import threading
import time
import unicodedata
from typing import Callable

from backend.services import ledmatrix
from backend.services.ledmatrix import I2C_BUS, I2C_SLAVE, i2c_kernel_bus_present

ADDRESS = 0x20
BLOCK_NAME = "LCDPLATE"
COLS, ROWS = 16, 2
REGISTERS = 22

IODIRA, IODIRB, GPPUA, GPIOA, GPIOB, OLATA, OLATB = 0x00, 0x01, 0x0C, 0x12, 0x13, 0x14, 0x15
BUTTON_BITS = 0x1F
BUTTONS = ("select", "right", "down", "up", "left")  # GPA0..4
BACKLIGHT, LED_A6, LED_A7 = 0x20, 0x40, 0x80  # port A, low = on
LED_B0, E, RW, RS = 0x01, 0x20, 0x40, 0x80  # port B

PLATES = {"led": "Separate RGB LED (Chinese plate)", "rgb": "RGB backlight (Adafruit)"}
LED_MODES = {"status": "Status", "level": "Sound level", "dark": "Off"}
BACKLIGHTS = {"always": "Always on", "10s": "10 s", "30s": "30 s", "60s": "1 min", "never": "Off"}
LIT_S = {"always": float("inf"), "10s": 10, "30s": 30, "60s": 60, "never": 0}  # after the last key
STATIONS = {"all": "All stations", "favorites": "Favorites"}
ACTIONS = {
    "none": "Nothing",
    "play_pause": "Play / pause",
    "stop": "Stop",
    "mute": "Mute on / off",
    "info": "Show address and details",
    "favorite": "Heart this station on / off",
    "next_favorite": "Next favorite station",
    "sleep": "Sleep timer: 30, 60, 90 min, off",
    "bluetooth": "Bluetooth on / off",
    "shutdown": "Shut down safely",
}
PRESSES = ("select_single", "select_double", "select_long")
CHOICES = {
    "plate": PLATES, "led": LED_MODES, "backlight": BACKLIGHTS, "stations": STATIONS,
    **{p: ACTIONS for p in PRESSES},
}
DEFAULTS = {
    "plate": "led", "led": "status", "backlight": "30s", "stations": "all",
    "select_single": "play_pause", "select_double": "info", "select_long": "sleep",
}

LED_COLOURS = {  # state -> red, green, blue
    "idle": (0, 0, 0), "playing": (0, 1, 0), "paused": (1, 1, 0), "muted": (1, 1, 0),
    "buffering": (0, 0, 1), "recording": (1, 0, 0),
}


# --- detection -----------------------------------------------------------------


def is_expander(raw: bytes) -> bool:
    """Are these 22 bytes an MCP23017 as it powers up, or as SAFYDO leaves it?
    The read starts wherever the chip's pointer stands, so try every turn."""
    if len(raw) != REGISTERS or len(set(raw)) < 2:
        return False
    for turn in range(REGISTERS):
        r = raw[turn:] + raw[:turn]
        if (
            r[IODIRA] in (0xFF, BUTTON_BITS) and r[IODIRB] in (0xFF, 0x00)
            and not any(r[0x02:0x0C])  # polarity, interrupts, IOCON: all untouched
            and r[GPPUA] in (0x00, BUTTON_BITS) and r[0x0D] == 0x00
        ):
            return True
    return False


def _kernel_read() -> bytes | None:
    path = f"/dev/i2c-{I2C_BUS}"
    if not os.path.exists(path):
        subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
    fd = os.open(path, os.O_RDWR)
    try:
        fcntl.ioctl(fd, I2C_SLAVE, ADDRESS)
        try:
            return os.read(fd, REGISTERS)
        except OSError:
            return b""
    finally:
        os.close(fd)


def _bitbang_read() -> bytes | None:
    """With the I2C driver off: GPIO 2/3 by hand, open drain. b"": no answer."""
    import lgpio  # type: ignore

    from backend.services.leds import _gpiochip_candidates
    from backend.services.si4705 import Si4705Error, _BitBangBus

    for chip in _gpiochip_candidates():
        try:
            h = lgpio.gpiochip_open(chip)
        except Exception:
            continue
        bus = None
        try:
            bus = _BitBangBus(lgpio, h, address=ADDRESS)
            if bus._sda() == 0 or lgpio.gpio_read(h, 3) == 0:
                return None  # a line held low: not an idle bus, leave it alone
            time.sleep(0.002)
            return bus.read(REGISTERS)
        except Si4705Error:
            return b""
        finally:
            if bus is not None:
                bus.release()
            lgpio.gpiochip_close(h)
    return None


def probe() -> bool | None:
    """True: an MCP23017 answers at 0x20. False: nothing, or something else.
    None: couldn't ask."""
    try:
        raw = _kernel_read() if i2c_kernel_bus_present() else _bitbang_read()
    except Exception:  # no lgpio, pins taken, a kernel driver on that address
        return None
    return None if raw is None else is_expander(raw)


# --- the plate -------------------------------------------------------------------


class I2cDev:
    def __init__(self) -> None:
        path = f"/dev/i2c-{I2C_BUS}"
        if not os.path.exists(path):
            subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
        self._fd = os.open(path, os.O_RDWR)
        try:
            fcntl.ioctl(self._fd, I2C_SLAVE, ADDRESS)
        except OSError:
            os.close(self._fd)
            raise

    def write(self, reg: int, value: int) -> None:
        os.write(self._fd, bytes((reg, value)))

    def read(self, reg: int) -> int:
        os.write(self._fd, bytes((reg,)))
        return os.read(self._fd, 1)[0]

    def close(self) -> None:
        os.close(self._fd)


# Characters 1..4: a block filled 1..4 of its 5 columns, for the volume bar.
PARTIAL = {n: [(0x1F << (5 - n)) & 0x1F] * 8 for n in range(1, 5)}
FULL = "\xff"
_SPELL = str.maketrans({
    "ß": "ss", "æ": "ae", "Æ": "AE", "œ": "oe", "Œ": "OE", "ø": "o", "Ø": "O", "ł": "l", "Ł": "L",
    "đ": "d", "Đ": "D", "ð": "d", "þ": "th", "ı": "i", "‘": "'", "’": "'", "‚": ",", "“": '"', "”": '"',
    "„": '"', "«": '"', "»": '"', "–": "-", "—": "-", "‐": "-", "‑": "-", "…": "...", "•": "*", "·": "-",
    "€": "EUR", "©": "(c)", "™": "TM", "×": "x", "\\": "/", "~": "-", "\t": " ", "\n": " ",
})


def plain(text: object) -> str:
    """The text in the characters every HD44780 has: accents dropped (ș -> s);
    letters of another alphabet become "?". Its ROM has no \\ and no ~."""
    flat = unicodedata.normalize("NFKD", str(text or "").translate(_SPELL)).translate(_SPELL)
    out = "".join(
        c if " " <= c <= "}" else "?" for c in flat if not unicodedata.combining(c)
    )
    return " ".join(out.split())


class Raw(str):
    """Made of the display's own characters: not to be spelled out."""


def bar(percent: float) -> Raw:
    """16 characters, 80 steps."""
    steps = round(max(0.0, min(100.0, percent)) / 100 * COLS * 5)
    full, rest = divmod(steps, 5)
    return Raw((FULL * full + (chr(rest) if rest else "")).ljust(COLS))


class Plate:
    """The expander and what hangs on it. One thread uses it."""

    def __init__(self, bus=None, plate: str = "led") -> None:
        self.bus = bus if bus is not None else I2cDev()
        self.plate = plate
        self._b = LED_B0  # port B outside a transfer: only the LED line counts
        self._a = -1
        self._shown = [" " * COLS] * ROWS
        self.display_answers: bool | None = None
        try:
            self._setup()
        except OSError:
            self.bus.close()
            raise

    def _setup(self) -> None:
        # Levels first, directions after, so nothing flashes on the way.
        self._a = -1
        self.light(False, (0, 0, 0))
        self.bus.write(OLATB, self._b)
        self.bus.write(GPPUA, BUTTON_BITS)
        self.bus.write(IODIRA, BUTTON_BITS)
        self.bus.write(IODIRB, 0x00)
        time.sleep(0.05)
        for wait in (0.005, 0.001, 0.001):
            self._nibble(0x3, 0)
            time.sleep(wait)
        self._nibble(0x2, 0)  # four bits at a time from here on
        self.command(0x28)    # two lines
        self.command(0x0C)    # on, no cursor
        self.command(0x06)    # left to right
        self.clear()
        for n, dots in PARTIAL.items():
            self.command(0x40 | n << 3)
            for row in dots:
                self._send(row, RS)
        self.display_answers = self._echo()
        self.clear()

    def _nibble(self, value: int, flags: int) -> None:
        data = sum(1 << (4 - i) for i in range(4) if value >> i & 1)  # D4..D7 = GPB4..1
        level = data | flags | self._b
        self.bus.write(OLATB, level | E)
        self.bus.write(OLATB, level)

    def _send(self, byte: int, flags: int = 0) -> None:
        self._nibble(byte >> 4, flags)
        self._nibble(byte & 0x0F, flags)

    def command(self, byte: int) -> None:
        self._send(byte)

    def clear(self) -> None:
        self.command(0x01)
        time.sleep(0.003)
        self._shown = [" " * COLS] * ROWS

    def _read_data(self) -> int:
        value = 0
        for _ in range(2):
            self.bus.write(OLATB, RS | RW | E | self._b)
            port = self.bus.read(GPIOB)
            self.bus.write(OLATB, RS | RW | self._b)
            value = value << 4 | sum(1 << i for i in range(4) if port >> (4 - i) & 1)
        return value

    def read_back(self, row: int, col: int, count: int) -> bytes:
        """What the display's own memory holds: proof that it took the text."""
        self.command(0x80 | (0x40 * row + col))
        self.bus.write(OLATB, RS | RW | self._b)
        self.bus.write(IODIRB, 0x1E)  # the data lines become inputs
        try:
            return bytes(self._read_data() for _ in range(count))
        finally:
            self.bus.write(OLATB, self._b)
            self.bus.write(IODIRB, 0x00)

    def _echo(self) -> bool:
        self.command(0x80)
        for c in b"SAFYDO":
            self._send(c, RS)
        return self.read_back(0, 0, 6) == b"SAFYDO"

    def show(self, lines: list[str]) -> None:
        """Only the characters that changed are sent."""
        for row in range(ROWS):
            want = lines[row][:COLS].ljust(COLS)
            have, at = self._shown[row], -1
            for col, c in enumerate(want):
                if c == have[col]:
                    continue
                if at != col:
                    self.command(0x80 | (0x40 * row + col))
                self._send(ord(c) & 0xFF, RS)
                at = col + 1
            self._shown[row] = want

    def light(self, backlight: bool, rgb: tuple[int, int, int]) -> None:
        if self.plate == "rgb":  # the LEDs are the backlight
            rgb = (rgb if any(rgb) else (1, 1, 1)) if backlight else (0, 0, 0)
        red, green, blue = rgb
        a7, b0 = (green, blue) if self.plate == "rgb" else (blue, green)
        a = (0 if backlight else BACKLIGHT) | (0 if red else LED_A6) | (0 if a7 else LED_A7)
        if a != self._a:
            self.bus.write(OLATA, a)
            self._a = a
        rest = 0 if b0 else LED_B0
        if rest != self._b:
            self._b = rest
            self.bus.write(OLATB, rest)

    def pressed(self) -> int:
        """Bit n = BUTTONS[n]."""
        return ~self.bus.read(GPIOA) & BUTTON_BITS

    def alive(self) -> bool:
        """False: it lost power and came back blank."""
        return self.bus.read(IODIRA) == BUTTON_BITS

    def close(self) -> None:
        """Dark and empty: 5 V stays on the header after a shutdown."""
        try:
            self.clear()
            self.light(False, (0, 0, 0))
        except OSError:
            pass
        finally:
            self.bus.close()


# --- buttons ------------------------------------------------------------------------


class Keys:
    """Button levels in, events out: up, down (repeating while held), left, right,
    select_single / _double / _long. A button that is down when we start (or a
    line that is stuck) counts only after it was seen released."""

    REPEAT_AFTER, REPEAT_EVERY = 0.5, 0.2
    LONG_S, DOUBLE_S = 0.8, 0.35

    def __init__(self, first: int = 0) -> None:
        self._stuck = first
        self._down: dict[str, float] = {}
        self._next: dict[str, float] = {}
        self._long = False
        self._single_due: float | None = None

    def feed(self, bits: int, now: float, double: bool = True) -> list[str]:
        """double False: nothing is set for a double press, so don't wait for one."""
        self._stuck &= bits
        bits &= ~self._stuck
        if bits.bit_count() > 2:
            return []  # no hand does that: a bad read
        out: list[str] = []
        for i, name in enumerate(BUTTONS):
            down, was = bool(bits >> i & 1), name in self._down
            if name == "select":
                self._select(down, was, now, double, out)
            elif down and not was:
                out.append(name)
                self._next[name] = now + self.REPEAT_AFTER
            elif down and name in ("up", "down") and now >= self._next[name]:
                out.append(name)
                self._next[name] = now + self.REPEAT_EVERY
            if down and not was:
                self._down[name] = now
            elif was and not down:
                del self._down[name]
        return out

    def _select(self, down: bool, was: bool, now: float, double: bool, out: list[str]) -> None:
        if down and not was:
            self._long = False
        elif down and not self._long and now - self._down["select"] >= self.LONG_S:
            self._long, self._single_due = True, None
            out.append("select_long")
        elif was and not down and not self._long:
            if self._single_due is not None:
                self._single_due = None
                out.append("select_double")
            elif double:
                self._single_due = now + self.DOUBLE_S
            else:
                out.append("select_single")
        if self._single_due is not None and not down and not was and now >= self._single_due:
            self._single_due = None
            out.append("select_single")


# --- what the display says -------------------------------------------------------------


class Screen:
    """Two lines out of a view; long ones scroll. A notice (volume, the next
    station) covers them for a moment."""

    HOLD_S, STEP_S, GAP = 2.0, 0.4, "   "

    def __init__(self) -> None:
        self._text = ["", ""]
        self._since = [0.0, 0.0]
        self._notice: tuple[list[str], float] | None = None
        self._pages: list[tuple[str, str]] = []
        self._pages_at = 0.0

    PAGE_S = 4.0

    def notice(self, first: str, second: str, now: float, seconds: float = 2.0) -> None:
        self._pages = []
        self._notice = ([first, second], now + seconds)

    def clear_notice(self) -> None:
        self._notice = None

    def pages(self, pages: list[tuple[str, str]], now: float) -> None:
        """Show these one after the other; again while they show: stop."""
        self._notice = None
        self._pages = [] if self._pages else pages
        self._pages_at = now

    def _scrolled(self, row: int, text: str, now: float) -> str:
        if text != self._text[row]:
            self._text[row], self._since[row] = text, now
        if len(text) <= COLS:
            return text
        loop = text + self.GAP
        turn = self.HOLD_S + len(loop) * self.STEP_S
        t = (now - self._since[row]) % turn
        at = 0 if t < self.HOLD_S else int((t - self.HOLD_S) / self.STEP_S) + 1
        return (loop * 2)[at % len(loop):][:COLS]

    def lines(self, view: dict, now: float) -> list[str]:
        if self._notice and now >= self._notice[1]:
            self._notice = None
        if self._notice:
            pair = self._notice[0]
        elif self._pages and now - self._pages_at < len(self._pages) * self.PAGE_S:
            pair = list(self._pages[int((now - self._pages_at) / self.PAGE_S)])
        else:
            self._pages = []
            pair = [view.get("line1") or "", view.get("line2") or ""]
        out = []
        for row, text in enumerate(pair):
            text = text if isinstance(text, Raw) else plain(text)
            out.append(self._scrolled(row, text, now).ljust(COLS))
        return out


# --- service ------------------------------------------------------------------------------


class LcdPlateService:
    """view(): {state, line1, line2, volume}, asked once a second.
    act(action): what a Select press or volume_up/_down does; may return
        ("notice", first, second) or ("pages", [(first, second), ...]).
    target(n): n steps further in what is playing -> (label, play()) or None.
    levels(): the VU levels, 0..1, for the LED as a level light."""

    TICK_S = 0.04
    VIEW_S = 1.0  # ~20 ms of CPU each; a key press looks at once
    SLOW_S = 0.7  # a Select action that takes longer says so
    SETTLE_S = 0.6  # zapping: only the station you stop at is played

    def __init__(self, cfg_get, cfg_set, view: Callable[[], dict], act: Callable[[str], tuple | None],
                 target: Callable[[int], tuple | None], levels: Callable[[], list[float]]) -> None:
        self._get, self._set = cfg_get, cfg_set
        self._view, self._act, self._target, self._levels = view, act, target, levels
        self.fitted: bool | None = None
        self.missing = False
        self.retired: str | None = None
        self.allowed = True
        self.running = False
        self.error = ""
        self._view_error = ""  # apart: over as soon as the player answers again
        self.display_answers: bool | None = None
        self.last_key = ""
        self.rows = ["", ""]
        self.meter_wanted = False
        self._screen = Screen()
        self._screen_lock = threading.Lock()
        self._jobs: queue.Queue = queue.Queue()
        self._running: dict[str, float] = {}  # Select actions under way, since when
        self._look = threading.Event()  # read the view again now
        self._stop = threading.Event()
        self._probe_lock = threading.Lock()
        self._thread: threading.Thread | None = None

    # settings

    def enabled(self) -> bool:
        return str(self._get("lcdplate.enabled") or "false").lower() in ("true", "1", "yes")

    def settings(self) -> dict:
        out: dict = {"enabled": self.enabled()}
        for key, choices in CHOICES.items():
            value = str(self._get(f"lcdplate.{key}"))
            out[key] = value if value in choices else DEFAULTS[key]
        return out

    def update(self, changes: dict) -> None:
        for key, value in changes.items():
            if key not in CHOICES or not isinstance(value, str) or value not in CHOICES[key]:
                raise ValueError(f"{key} must be one of {', '.join(CHOICES.get(key, ()))}")
        for key, value in changes.items():
            self._set(f"lcdplate.{key}", value)

    def state(self) -> dict:
        return {
            **self.settings(),
            "fitted": self.fitted,
            "running": self.running,
            "error": self.error or self._view_error,
            "display_answers": self.display_answers,
            "last_key": self.last_key,
            "screen": ["".join(c if " " <= c <= "}" else "\u2588" if c == FULL else "\u258c" for c in r) for r in self.rows],
            "choices": {k: [{"id": i, "label": v} for i, v in c.items()] for k, c in CHOICES.items()},
            "address": f"0x{ADDRESS:02x}",
        }

    # detection, on and off

    def detect(self, header_clear: bool) -> bool | None:
        with self._probe_lock:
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
        if not self.missing:
            return None
        self._set("lcdplate.enabled", "false")
        ledmatrix.set_boot_block(False, name=BLOCK_NAME)
        self.missing = False
        self.retired = "lcdplate"
        print("lcdplate: switched off, nothing answers at 0x20", flush=True)
        return "lcdplate"

    def switch(self, on: bool) -> None:
        if on:
            ledmatrix.set_boot_block(True, name=BLOCK_NAME)
            if not ledmatrix.live_i2c(True, BLOCK_NAME):
                raise RuntimeError("I2C did not come up (dtparam i2c_arm=on). Reboot to finish")
            self.allowed, self.error = True, ""
            self._set("lcdplate.enabled", "true")
            return
        self._set("lcdplate.enabled", "false")
        for _ in range(60):
            if not self.running:
                break
            time.sleep(0.05)
        ledmatrix.set_boot_block(False, name=BLOCK_NAME)
        ledmatrix.live_i2c(False, BLOCK_NAME)

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, daemon=True, name="lcd-plate")
        self._thread.start()
        threading.Thread(target=self._work, daemon=True, name="lcd-keys").start()

    def stop(self) -> None:
        """Waits until the display is dark."""
        self._stop.set()
        self._jobs.put(None)
        if self._thread is not None:
            self._thread.join(3)

    # keys -> what they do, on a thread of its own

    def _say(self, first: str, second: str = "", seconds: float = 2.0) -> None:
        with self._screen_lock:
            self._screen.notice(first, second, time.monotonic(), seconds)

    def _start(self, action: str) -> None:
        """A Select action, on its own thread: connecting a speaker takes up to
        90 s, and the other keys go on meanwhile."""
        if action in self._running:
            self._say("One moment...")
            return
        self._running[action] = time.monotonic()

        def run() -> None:
            try:
                self._do(action)
            except Exception as exc:  # noqa: BLE001 - said on the display, and in the log
                print(f"lcdplate {action}: {exc}", flush=True)
                why = str(exc).split(" (")[0].split("\n")[0]  # addresses and script output: the log
                self._say("Not now", why, 3 if len(why) <= COLS else min(12, 3 + (len(why) - COLS) * Screen.STEP_S + 1))
            finally:
                self._running.pop(action, None)

        threading.Thread(target=run, daemon=True, name="lcd-select").start()

    def _shown_view(self, view: dict, now: float) -> dict:
        """The view, or that a slow Select action is still at it."""
        if any(now - since > self.SLOW_S for since in list(self._running.values())):
            return {**view, "line1": "One moment...", "line2": ""}
        return view

    def _do(self, action: str) -> None:
        answer = self._act(action)
        self._look.set()
        if not answer:
            return
        if answer[0] == "pages":
            with self._screen_lock:
                self._screen.pages(answer[1], time.monotonic())
        else:
            self._say(answer[1], answer[2])

    def _play(self, label: str, play: Callable[[], None]) -> None:
        try:
            play()
        except Exception as exc:  # noqa: BLE001 — said on the display, and in the log
            print(f"lcdplate: {label}: {exc}", flush=True)
            self._say("Can't play", label, 3)
        else:
            with self._screen_lock:
                self._screen.clear_notice()
        self._look.set()

    def _step(self, n: int):
        """Collect further presses while the name of where they lead shows, then
        play that. Returns a job of another kind that came in between."""
        other = None
        while True:
            found = self._target(n) if n else None
            if found:
                self._say(">> " + found[0] if n > 0 else "<< " + found[0], "", 20)
            else:
                self._say("Back to this one" if not n else "Nothing further", "", 2)
            try:
                job = self._jobs.get(timeout=self.SETTLE_S)
            except queue.Empty:
                break
            if job in ("left", "right"):
                n += 1 if job == "right" else -1
                continue
            other = job
            break
        if found:
            # On its own thread: connecting may take a while, the keys go on.
            threading.Thread(target=self._play, args=found, daemon=True, name="lcd-play").start()
        return other

    def _work(self) -> None:
        job = None
        while not self._stop.is_set():
            job = job or self._jobs.get()
            if job is None:
                continue
            now, job = job, None
            try:
                if now in ("left", "right"):
                    job = self._step(1 if now == "right" else -1)
                elif now in ("up", "down"):
                    self._do(f"volume_{now}")
                else:
                    action = self.settings()[now]
                    if action != "none":
                        self._start(action)
            except Exception as exc:  # noqa: BLE001 — a key must never take anything down
                print(f"lcdplate {now}: {exc}", flush=True)
                self._say("Not now", str(exc), 3)

    # the plate itself

    def _led(self, mode: str, view: dict) -> tuple[int, int, int]:
        if mode == "dark":
            return (0, 0, 0)
        state = str(view.get("state") or "idle")
        if mode == "level":
            level = max(self._levels() or [0.0]) if state in ("playing", "recording") else 0.0
            return (0, 0, 0) if level < 0.08 else (0, 1, 0) if level < 0.6 else (1, 1, 0) if level < 0.85 else (1, 0, 0)
        return LED_COLOURS.get(state, (0, 0, 0))

    def _run(self) -> None:
        plate = keys = None
        s = self.settings()
        view: dict = {}
        view_at = checked_at = touched = retry_at = 0.0
        volume = None
        while not self._stop.is_set():
            now = time.monotonic()
            if now - view_at >= self.VIEW_S or self._look.is_set():
                self._look.clear()
                view_at = now
                s = self.settings()
                self.meter_wanted = bool(plate and s["led"] == "level")
                if plate is not None:
                    try:
                        view, self._view_error = self._view(), ""
                    except Exception as exc:  # noqa: BLE001 — keep what was there
                        self._view_error = str(exc)[:200]
                    if volume is not None and view.get("volume") != volume:
                        self._say(f"Volume {view.get('volume')} %", bar(view.get("volume") or 0), 1.8)
                    volume = view.get("volume")
            try:
                if not (s["enabled"] and self.allowed):
                    if plate is not None:
                        plate.close()
                        plate, self.running, self.rows = None, False, ["", ""]
                    self.error, retry_at = "", 0.0
                    self._stop.wait(0.5)
                    continue
                if plate is None:
                    if now < retry_at:
                        self._stop.wait(0.5)
                        continue
                    plate = Plate(plate=s["plate"])
                    self.display_answers = plate.display_answers
                    keys, volume = Keys(plate.pressed()), None
                    self.running, self.error, self.fitted = True, "", True
                    touched = checked_at = now
                    self._look.set()
                    continue
                if now - checked_at > 5:
                    checked_at = now
                    if not plate.alive():
                        raise OSError("it lost power")
                for event in keys.feed(plate.pressed(), now, s["select_double"] != "none"):
                    touched, self.last_key = now, event
                    if event not in ("up", "down") or self._jobs.qsize() < 2:  # a held key never piles up
                        self._jobs.put(event)
                with self._screen_lock:
                    self.rows = self._screen.lines(self._shown_view(view, now), now)
                plate.show(self.rows)
                if plate.plate != s["plate"]:
                    plate.plate = s["plate"]
                lit = now - touched < LIT_S[s["backlight"]]
                plate.light(lit, self._led(s["led"], view))
                self._stop.wait(self.TICK_S)
            except OSError as exc:
                self.error = f"The LCD plate stopped answering ({exc.strerror or exc})"
                print(f"lcdplate: {self.error}", flush=True)
                if plate is not None:
                    try:
                        plate.close()
                    except OSError:
                        pass
                plate, self.running, retry_at = None, False, now + 10
            except Exception as exc:  # noqa: BLE001 — a display must not take anything down
                self.error = str(exc)[:200]
                self._stop.wait(1)
        if plate is not None:
            plate.close()
        self.running = False


if __name__ == "__main__":  # sudo python3 -m backend.services.lcdplate   (looks, changes nothing)
    print({"plate at 0x20": probe()})
