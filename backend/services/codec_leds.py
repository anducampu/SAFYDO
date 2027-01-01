"""The Codec Zero's two LEDs and its button (docs/codec-zero.md).

Green (BCM GPIO 23) is on while the line out is on, red (GPIO 24) while the
speaker is on. Brightness follows what that output plays at: the main volume
(mpv's, which every output gets) times the output's own level within its
range, squared for the eye; a muted player leaves a faint glow, so the LED
still says the output is switched on.

Software PWM (lgpio tx_pwm) at 120 Hz: measured ~0.9 % of a core for both pins
at 200 Hz on the 3 A+, so lower here, and none at all for an LED that is fully
off or fully on (a plain level). One thread opens the chip and does every call:
lgpio handles are thread-affine.

The button (GPIO 27, pulled up: pressed = low) is read through an lgpio alert
with a 10 ms debounce; the callback only queues the edge, the worker classifies
it: a short press, a double one (second press within DOUBLE_S) or a long one
(fired while still held, at LONG_S, so it is felt), and calls on_press with the
action mapped in Settings (codec_zero.button_*).

The pins are the Blinkt's (23 data, 24 clock). The Codec Zero has an ID EEPROM,
so with it fitted the Blinkt is never offered (gpio_boards.py); we still stand
down while the Blinkt is on, in case a config from before says so.
"""

from __future__ import annotations

import queue
import threading
import time
from typing import Callable

try:
    import lgpio  # type: ignore

    _HAVE_LGPIO = True
except ImportError:  # pragma: no cover - dev machine
    _HAVE_LGPIO = False

from backend.services import codec_zero
from backend.services.mpv import MpvError

GREEN = 23  # line out
RED = 24  # speaker
BUTTON = 27
PWM_HZ = 120
TICK_S = 0.05  # the button's resolution
LED_EVERY = 6  # LEDs every 0.3 s
LONG_S = 0.8
DOUBLE_S = 0.35
GLOW = 3.0  # % duty while muted
MIN_ON = 4.0  # % duty at the lowest audible level: still visibly on


def duty_for(volume: float, level_db: float, lo: float, hi: float, muted: bool) -> float:
    """0-100 % for an output that is on."""
    if muted:
        return GLOW
    master = max(0.0, min(1.0, volume / 100.0))
    out = max(0.0, min(1.0, (level_db - lo) / (hi - lo))) if hi > lo else 1.0
    b = master * out
    return round(MIN_ON + (100.0 - MIN_ON) * b * b, 1)


class CodecLeds:
    def __init__(
        self,
        codec,
        cfg_get: Callable,
        blinkt_on: Callable[[], bool],
        on_press: Callable[[str], None] | None = None,
    ) -> None:
        self.codec = codec
        self.mpv = codec.mpv
        self._cfg_get = cfg_get
        self._blinkt_on = blinkt_on
        self._on_press = on_press
        self._edges: queue.SimpleQueue = queue.SimpleQueue()  # (level, monotonic)
        self._cb = None
        self._down_at: float | None = None
        self._long_fired = False
        self._single_due: float | None = None
        self.button_ok = False
        self.last_press = ""
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.duty = {GREEN: 0.0, RED: 0.0}
        self.error = "" if _HAVE_LGPIO else "lgpio not importable"
        self._enabled = False
        self._enabled_at = -1e9

    def enabled(self) -> bool:
        """The pins are ours: a Codec Zero, and no Blinkt on the same pins.
        Re-checked every 2 s, not on every 50 ms tick: finding the card reads
        every /proc/asound card's info, on boxes with no Codec Zero too."""
        now = time.monotonic()
        if now - self._enabled_at >= 2.0:
            self._enabled_at = now
            self._enabled = _HAVE_LGPIO and codec_zero.card() is not None and not self._blinkt_on()
        return self._enabled

    def wanted(self) -> dict[int, float]:
        s = self.codec.settings()
        if not s["leds"] or not (s["line_out"] or s["speaker"]):
            return {GREEN: 0.0, RED: 0.0}
        ceiling = max(5, min(100, int(s.get("led_brightness") or 100))) / 100.0
        volume = self.mpv.get_property_safe("volume", 0) if self.mpv.available() else 0
        muted = bool(self.mpv.get_property_safe("mute", False)) if self.mpv.available() else False
        try:
            volume = float(volume or 0)
        except (TypeError, ValueError):
            volume = 0.0
        lo, hi, _ = codec_zero.RANGES["line_out_db"]
        green = duty_for(volume, s["line_out_db"], lo, hi, muted) if s["line_out"] else 0.0
        lo, hi, _ = codec_zero.RANGES["speaker_db"]
        red = duty_for(volume, s["speaker_db"], lo, hi, muted) if s["speaker"] else 0.0
        return {GREEN: round(green * ceiling, 1), RED: round(red * ceiling, 1)}

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, daemon=True, name="codec-leds")
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _set(self, h: int, pin: int, duty: float) -> None:
        if duty <= 0:
            lgpio.tx_pwm(h, pin, 0, 0)
            lgpio.gpio_write(h, pin, 0)
        elif duty >= 100:
            lgpio.tx_pwm(h, pin, 0, 0)
            lgpio.gpio_write(h, pin, 1)
        else:
            lgpio.tx_pwm(h, pin, PWM_HZ, duty)
        self.duty[pin] = duty

    def _release(self, h: int) -> None:
        if self._cb is not None:
            try:
                self._cb.cancel()
            except Exception:  # noqa: BLE001
                pass
            self._cb = None
            try:
                lgpio.gpio_free(h, BUTTON)
            except Exception:  # noqa: BLE001
                pass
        self.button_ok = False
        for pin in (GREEN, RED):
            try:
                self._set(h, pin, 0)
                lgpio.gpio_free(h, pin)
            except Exception:  # noqa: BLE001
                pass
        try:
            lgpio.gpiochip_close(h)
        except Exception:  # noqa: BLE001
            pass
        self.duty = {GREEN: 0.0, RED: 0.0}

    def _open(self) -> int | None:
        from backend.services.leds import _gpiochip_candidates  # noqa: PLC0415

        for chip in _gpiochip_candidates():
            try:
                h = lgpio.gpiochip_open(chip)
            except Exception:  # noqa: BLE001
                continue
            try:
                lgpio.gpio_claim_output(h, GREEN, 0)
                lgpio.gpio_claim_output(h, RED, 0)
                self.error = ""
                self._claim_button(h)
                return h
            except Exception as exc:  # noqa: BLE001
                self.error = f"GPIO 23/24: {exc}"[:200]
                try:
                    lgpio.gpiochip_close(h)
                except Exception:  # noqa: BLE001
                    pass
        return None

    def _claim_button(self, h: int) -> None:
        try:
            try:
                lgpio.gpio_claim_alert(h, BUTTON, lgpio.BOTH_EDGES, lgpio.SET_PULL_UP)
            except Exception:  # noqa: BLE001 - a kernel without bias: the board pulls up
                lgpio.gpio_claim_alert(h, BUTTON, lgpio.BOTH_EDGES)
            lgpio.gpio_set_debounce_micros(h, BUTTON, 10_000)
            edges = self._edges

            def cb(_chip, _gpio, level, _tick):  # lgpio's thread: queue only
                edges.put((level, time.monotonic()))

            self._cb = lgpio.callback(h, BUTTON, lgpio.BOTH_EDGES, cb)
            self.button_ok = True
        except Exception as exc:  # noqa: BLE001
            self.error = f"button (GPIO 27): {exc}"[:200]

    def _fire(self, press: str) -> None:
        action = str(self.codec.settings().get(f"button_{press}") or "none")
        self.last_press = f"{press}: {action}"
        if action != "none" and self._on_press is not None:
            # Off this thread: an action may take seconds (Bluetooth, shutdown).
            threading.Thread(target=self._on_press, args=(action,), daemon=True, name="codec-button").start()

    def _button_tick(self, now: float) -> None:
        while True:
            try:
                level, at = self._edges.get_nowait()
            except queue.Empty:
                break
            if level == 0 and self._down_at is None:  # pressed
                self._down_at = at
                self._long_fired = False
            elif level == 1 and self._down_at is not None:  # released
                held = at - self._down_at
                self._down_at = None
                if self._long_fired or held >= LONG_S:
                    if not self._long_fired:
                        self._fire("long")
                    self._single_due = None
                elif self._single_due is not None:
                    self._single_due = None
                    self._fire("double")
                else:
                    self._single_due = at + DOUBLE_S
        if self._down_at is not None and not self._long_fired and now - self._down_at >= LONG_S:
            self._long_fired = True
            self._single_due = None
            self._fire("long")
        if self._single_due is not None and now >= self._single_due and self._down_at is None:
            self._single_due = None
            self._fire("single")

    def _run(self) -> None:
        h: int | None = None
        retry_at = 0.0
        tick = 0

        while not self._stop.wait(TICK_S):
            try:
                if not self.enabled():
                    if h is not None:
                        self._release(h)
                        h = None
                    # Nothing to drive: no need to wake 20 times a second.
                    self._stop.wait(2.0)
                    continue
                if h is None:
                    if time.monotonic() < retry_at:
                        continue
                    h = self._open()
                    if h is None:
                        retry_at = time.monotonic() + 30
                        continue
                if self.button_ok:
                    self._button_tick(time.monotonic())
                tick += 1
                if tick % LED_EVERY:
                    continue
                for pin, duty in self.wanted().items():
                    if abs(duty - self.duty[pin]) >= 0.5 or (duty == 0) != (self.duty[pin] == 0):
                        self._set(h, pin, duty)
            except (MpvError, OSError, ValueError) as exc:
                self.error = str(exc)[:200]
            except Exception as exc:  # noqa: BLE001 - lgpio raises its own error type
                self.error = str(exc)[:200]
                if h is not None:
                    self._release(h)
                    h = None
                retry_at = time.monotonic() + 30
        if h is not None:
            self._release(h)

    def state(self) -> dict:
        return {
            "enabled": self.enabled(),
            "green": self.duty[GREEN],
            "red": self.duty[RED],
            "button": self.button_ok,
            "last_press": self.last_press,
            "error": self.error,
        }
