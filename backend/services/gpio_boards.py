"""What is on the 40-pin header, and which GPIO features may be on together.

Safety is the first rule (user, 2026-12-21). Every board SAFYDO knows declares
what it does to the header in `SPECS`: the BCM pins it drives or reads, its I2C
addresses, whether it physically covers the header, and whether it may share
the header at all. `conflict(a, b)` is the one place that decides whether two
of them may be on together; `refusal(feature)` is the one place that says no
to an "on". The rules, in order (docs/gpio-rules.md):

1. **Alone.** A board marked `alone` runs with nothing else. Every board is
   alone until its spec has been reviewed for sharing (the default), and every
   HAT SAFYDO doesn't know (found by its ID EEPROM) is alone.
2. **Covers the header.** A board that sits over the 40 pins (a HAT, the
   Blinkt) leaves no room for anything else, whatever its pins.
3. **Pins.** Two boards never share a pin. The one exception is the I2C bus
   (GPIO 2/3): two I2C devices at different addresses may share it.
4. **Power.** The worst-case draw on the 3.3 V pins together stays within
   `RAIL_3V3_BUDGET_MA`.
5. **Found wins.** A board that answered on the header is never overruled by
   one the owner only says is there (the Blinkt and FM TX can't be detected).

Detection runs once at backend start, before anything claims a pin (the LED
workers start after it), and again on "Scan again". A tuner or matrix the box
is set up for is asked too: if it no longer answers, its option is switched
off and its config.txt block removed (user, 2026-12-18). Per board:

- **Inky pHAT e-paper**: first of all, because its BUSY output is on GPIO 17,
  which the Si4705's probe drives. GPIO 17 is only listened to; when a board
  holds it, no other probe that drives pins runs (inky_panel.probe).
- **DABBoard FM tuner**: asked over SPI (radio_detect.py).
- **Si4705 FM tuner module**: asked over I2C at 0x11 (si4705.probe), only when
  no DABBoard and no HAT answered, since it pulses GPIO 17.
- **5x5 RGB matrix** (IS31FL3731): a one-byte read at 0x74 (ledmatrix.probe),
  only when no tuner and no HAT is there.
- **LCD plate** (MCP23017): a read of its registers at 0x20 (lcdplate.probe),
  only when nothing else was found.
- **Any HAT with an ID EEPROM**: the firmware puts it in /proc/device-tree/hat.
- **Blinkt (APA102 strip)** and **FM TX** (a wire on GPIO 4): can't be
  detected; the owner says.

Owner's choices on top (2026-12-02, 2026-12-21): the Blinkt and the matrix
are offered only when no other board answered; FM TX switches the Blinkt off
first rather than being refused. The matrix and FM TX can't run together:
the matrix's INT pin sits on GPIO 4.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

HAT_DIR = Path("/proc/device-tree/hat")

I2C_PINS = frozenset({2, 3})
# What the Pi's 3.3 V pins can give add-on boards, with margin. The regulator
# also feeds the SoC's I/O; Raspberry Pi only promises a modest share to the
# header, so stay well inside it.
RAIL_3V3_BUDGET_MA = 250


@dataclass(frozen=True)
class BoardSpec:
    id: str
    label: str
    pins: frozenset = frozenset()      # BCM pins it drives or reads
    i2c: frozenset = frozenset()       # addresses on bus 1 (GPIO 2/3)
    covers_header: bool = False        # physically sits over the 40 pins
    alone: bool = True                 # reviewed for sharing? (default: no)
    detectable: bool = False
    rail_3v3_ma: int = 0               # worst-case draw from the 3.3 V pins


SPECS: dict[str, BoardSpec] = {
    "dabboard": BoardSpec(
        "dabboard", "DABBoard FM tuner",
        pins=frozenset({7, 8, 9, 10, 11, 18, 19, 20, 21, 23}),
        covers_header=True, alone=True, detectable=True,
    ),
    "si4705": BoardSpec(
        "si4705", "Si4705 FM tuner",
        pins=frozenset({2, 3, 17, 27, 18, 19, 20, 21}), i2c=frozenset({0x11}),
        alone=True, detectable=True, rail_3v3_ma=60,
    ),
    "blinkt": BoardSpec(
        "blinkt", "Blinkt LED meter",
        pins=frozenset({23, 24}), covers_header=True, alone=True,
    ),
    "fmtx": BoardSpec(
        # A wire (or filter) on GPIO 4, pin 7. GPCLK0 at a few mA.
        "fmtx", "FM transmitter",
        pins=frozenset({4}), alone=False,
    ),
    "ledmatrix": BoardSpec(
        # Pimoroni 5x5 RGB Matrix breakout: IS31FL3731 at 0x74. Its 5 pins
        # (2-6V, SDA, SCL, INT, GND) sit straight on header pins 1, 3, 5, 7, 9,
        # so INT lands on pin 7 = GPIO 4, the FM transmitter's pin (user,
        # 2026-12-21). GPIO 4 is the matrix's then: SAFYDO never drives it, and
        # FM TX can't run. The draw is capped in software (ledmatrix.CURRENT_CAP_MA).
        "ledmatrix", "5x5 RGB matrix",
        pins=I2C_PINS | {4}, i2c=frozenset({0x74}), alone=False, detectable=True,
        rail_3v3_ma=150,
    ),
    "inkyphat": BoardSpec(
        # Pimoroni Inky pHAT e-paper: SPI0, DC 22, RST 27, BUSY 17 (an output of
        # the panel), ID EEPROM on I2C. A pHAT over all 40 pins. The draw is an
        # estimate, only while it refreshes.
        "inkyphat", "Inky pHAT e-paper",
        pins=I2C_PINS | {8, 10, 11, 17, 22, 27}, i2c=frozenset({0x50}),
        covers_header=True, alone=True, detectable=True, rail_3v3_ma=50,
    ),
    "lcdplate": BoardSpec(
        # 16x2 LCD plate with buttons: MCP23017 on I2C, no other pin used. Sits
        # over the header; the display and its light run from 5 V, not 3.3 V.
        "lcdplate", "LCD plate with buttons",
        pins=I2C_PINS, i2c=frozenset({0x20}), covers_header=True, alone=True, detectable=True,
    ),
}
# A board that holds GPIO 17 without being recognised: treated as an unknown HAT.
UNKNOWN_17 = "hat:Unknown board on GPIO 17"

RADIO_BOARDS = ("dabboard", "si4705")
LED_FEATURES = ("blinkt", "ledmatrix")
LABELS = {k: v.label for k, v in SPECS.items()}


def spec_for(feature: str) -> BoardSpec:
    """A HAT SAFYDO doesn't know ("hat:<product>") covers the header and runs
    alone; so does any id without a spec."""
    if feature in SPECS:
        return SPECS[feature]
    name = feature.removeprefix("hat:")
    return BoardSpec(feature, name, covers_header=True, alone=True, detectable=True)


def label_of(feature: str) -> str:
    return spec_for(feature).label


def conflict(a: str, b: str) -> str:
    """Why boards `a` and `b` can't be on the header together, or "" if they
    can. Symmetric; a board never conflicts with itself."""
    if a == b:
        return ""
    sa, sb = spec_for(a), spec_for(b)
    for s, other in ((sa, sb), (sb, sa)):
        if s.alone:
            return f"{s.label} runs only on its own"
    for s in (sa, sb):
        if s.covers_header:
            return f"{s.label} covers the header"
    shared = sa.pins & sb.pins
    if shared:
        if not (shared <= I2C_PINS and sa.i2c and sb.i2c):
            return f"{sa.label} and {sb.label} both use GPIO {', '.join(map(str, sorted(shared)))}"
        same = sa.i2c & sb.i2c
        if same:
            return f"{sa.label} and {sb.label} both answer at I2C 0x{min(same):02x}"
    if sa.rail_3v3_ma + sb.rail_3v3_ma > RAIL_3V3_BUDGET_MA:
        return f"{sa.label} and {sb.label} together could draw more than the 3.3 V pins give"
    return ""


def _hat_product() -> str:
    try:
        raw = (HAT_DIR / "product").read_bytes()
    except OSError:
        return ""
    return raw.rstrip(b"\0").decode("utf-8", "replace").strip()


class GpioBoards:
    def __init__(
        self,
        radio,
        radio_active: Callable[[], bool],
        leds_on: Callable[[], bool],
        fmtx_on: Callable[[], bool] = lambda: False,
        matrix=None,
        inky=None,
        lcd=None,
    ) -> None:
        self.radio = radio
        self._radio_active = radio_active
        self._leds_on = leds_on
        self._fmtx_on = fmtx_on
        # LedMatrixService, or None on a build without it (tests).
        self.matrix = matrix
        self.inky = inky  # InkyService, or None
        self.lcd = lcd  # LcdPlateService, or None
        self.hat = ""
        self.scanned_at = 0.0

    # --- detection ---------------------------------------------------------

    def scan(self) -> dict:
        """Probe the header. A configured tuner or matrix is checked through
        its own bus; one that is gone is switched off here. A probe stands down
        while its device runs (its result is then kept from the last scan)."""
        self.hat = _hat_product()
        others = bool(self.hat)
        inky = self.inky
        taken = False
        # Never while a tuner runs: GPIO 17 may be its reset line.
        if inky is not None and not self.hat and not self.radio.busy():
            from backend.services.leds import radio_overlay_board

            answer = inky.detect(tuner_configured=radio_overlay_board() == "si4705")
            taken = inky.holds_header()
            if answer is None and not taken:
                others = True  # couldn't listen on GPIO 17: then don't drive it
            try:
                inky.retire_missing()
            except OSError as exc:
                print(f"gpio: could not switch the missing e-paper off: {exc}", flush=True)
        if taken:
            self.radio.header_taken(certain=bool(inky.fitted))
        else:
            self.radio.detect(others=others)
        try:
            self.radio.retire_missing()
        except (OSError, ValueError) as exc:
            print(f"gpio: could not switch the missing tuner off: {exc}", flush=True)
        if self.matrix is not None:
            # The matrix is only asked on a header nothing else answered on:
            # its probe drives GPIO 2/3 by hand when the I2C driver is off.
            tuner = bool(self.radio.fitted) or bool(self._radio_active())
            self.matrix.detect(header_clear=not self.hat and not tuner)
            try:
                self.matrix.retire_missing()
            except OSError as exc:
                print(f"gpio: could not switch the missing matrix off: {exc}", flush=True)
        if self.lcd is not None:
            # Same bus, same reason: only on a header nothing else answered on.
            self.lcd.detect(header_clear=not others and not taken and not self._radio_active()
                            and not [d for d in self.detected() if d != "lcdplate"])
            try:
                self.lcd.retire_missing()
            except OSError as exc:
                print(f"gpio: could not switch the missing LCD plate off: {exc}", flush=True)
        self.scanned_at = time.time()
        return self.summary()

    def detected(self) -> list[str]:
        found = []
        if self.radio.fitted and self.radio.fitted_board:
            found.append(self.radio.fitted_board)
        if self.matrix is not None and self.matrix.fitted:
            found.append("ledmatrix")
        if self.lcd is not None and self.lcd.fitted:
            found.append("lcdplate")
        if self.inky is not None:
            if self.inky.fitted:
                found.append("inkyphat")
            elif self.inky.maybe:
                found.append(UNKNOWN_17)
        if self.hat:
            found.append(f"hat:{self.hat}")
        return found

    # --- policy ------------------------------------------------------------

    def active_all(self) -> list[str]:
        """Every GPIO feature that is on. The radio counts from the moment its
        option or its config.txt block is set, as the board boots with it."""
        on = []
        if self._radio_active():
            on.append(self.radio.board)
        if self._fmtx_on():
            on.append("fmtx")
        if self._leds_on():
            on.append("blinkt")
        if self.matrix is not None and self.matrix.enabled():
            on.append("ledmatrix")
        if self.inky is not None and self.inky.enabled():
            on.append("inkyphat")
        if self.lcd is not None and self.lcd.enabled():
            on.append("lcdplate")
        return on

    def active(self) -> str | None:
        """The first feature that is on (older callers and the UI's badge)."""
        on = self.active_all()
        return on[0] if on else None

    def _gives_way(self, feature: str, current: str) -> bool:
        """FM TX switches the Blinkt off rather than being refused (owner's
        choice, 2026-12-02); the caller turns it off first."""
        return feature == "fmtx" and current == "blinkt"

    def refusal(self, feature: str) -> str:
        """Why `feature` may not be switched on now, or "" if it may."""
        for current in self.active_all():
            if current == feature or self._gives_way(feature, current):
                continue
            why = conflict(feature, current)
            if why:
                return f"{label_of(current)} is on. Turn it off first: {why}"
        found = [d for d in self.detected() if d != feature]
        if feature == "inkyphat":
            # It may be the board nobody recognised: the owner says.
            found = [d for d in found if d != UNKNOWN_17]
        if feature in LED_FEATURES and found:
            # Owner's rule: an LED meter only on a header nothing else answered on.
            return f"{label_of(found[0])} is on the header, so the {label_of(feature)} isn't offered"
        for board in found:
            why = conflict(feature, board)
            if why:
                return f"{label_of(board)} is on the header: {why}"
        if feature in RADIO_BOARDS and self.radio.fitted is False and feature not in self.active_all():
            return "No FM tuner answered on the header. Fit it with the power off, then Scan again"
        if feature == "inkyphat" and self.inky is not None:
            if self.inky.info.get("unsupported"):
                return "This Inky is another model. Only the red and the red/yellow Inky pHATs are supported"
            if not self.inky.holds_header() and not self.inky.enabled():
                return "No Inky pHAT answered. Fit it with the power off, then Scan again"
        if feature == "ledmatrix" and self.matrix is not None and not self.matrix.fitted \
                and not self.matrix.enabled():
            return "No 5x5 matrix answered at I2C 0x74. Fit it with the power off, then Scan again"
        if feature == "lcdplate" and self.lcd is not None and not self.lcd.fitted and not self.lcd.enabled():
            return "No LCD plate answered at I2C 0x20. Fit it with the power off, then Scan again"
        return ""

    def offered(self, feature: str) -> bool:
        return not self.refusal(feature) or feature in self.active_all()

    def blinkt_offered(self) -> bool:
        return self.offered("blinkt")

    def fmtx_offered(self) -> bool:
        return self.offered("fmtx")

    def matrix_offered(self) -> bool:
        return self.offered("ledmatrix")

    def inky_offered(self) -> bool:
        return self.offered("inkyphat")

    def lcd_offered(self) -> bool:
        return self.offered("lcdplate")

    def rules(self) -> list[dict]:
        """Every known pair and whether it may share the header (for the UI)."""
        ids = list(SPECS)
        out = []
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                why = conflict(a, b)
                out.append({"a": a, "b": b, "ok": not why, "why": why})
        return out

    def summary(self) -> dict:
        m = self.matrix
        return {
            "detected": [{"id": d, "label": label_of(d)} for d in self.detected()],
            "active": self.active(),
            "active_all": self.active_all(),
            "blinkt_offered": self.blinkt_offered(),
            "fmtx_offered": self.fmtx_offered(),
            "matrix_offered": self.matrix_offered(),
            "inky_offered": self.inky_offered(),
            "lcd_offered": self.lcd_offered(),
            "tuner_probe": self.radio.fitted,  # True / False / None (not asked)
            "tuner_board": self.radio.fitted_board,
            "tuner_chip": self.radio.chip_info,
            "matrix_probe": m.fitted if m is not None else None,
            "scanned_at": self.scanned_at,
            # Switched off this run because it did not answer; and a tuner whose
            # overlay this boot still loaded (pins free after a reboot).
            "retired": self.radio.retired or (m.retired if m is not None else None),
            "reboot_frees": self.radio.pins_held(),
            "boards": [
                {"id": s.id, "label": s.label, "pins": sorted(s.pins),
                 "i2c": [f"0x{a:02x}" for a in sorted(s.i2c)], "alone": s.alone,
                 "covers_header": s.covers_header, "detectable": s.detectable}
                for s in SPECS.values()
            ],
            "rules": self.rules(),
        }
