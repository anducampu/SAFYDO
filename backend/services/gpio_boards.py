"""What is on the 40-pin header, and which GPIO feature may be on.

Detection runs once at backend start, before anything claims a pin (the Blinkt
worker starts after it), and again on "Scan again". A tuner the box is set up
for (radio option / config.txt block) is asked too: if it no longer answers,
the option is switched off and its block removed, so the pins are free for the
FM transmitter or the Blinkt after the next reboot (user, 2026-12-18). Per board:

- **DABBoard FM tuner**: asked over SPI (radio_detect.py). Detectable.
- **Si4705 FM tuner module**: asked over I2C at 0x11 (si4705.probe), only when
  no DABBoard and no HAT answered, since it pulses GPIO 17. Detectable.
- **Any HAT with an ID EEPROM**: the firmware puts it in /proc/device-tree/hat.
  Reported by name so it blocks the Blinkt even when SAFYDO doesn't know it.
- **Blinkt (APA102 strip)**: write-only, so it cannot be detected. The user says
  it is fitted, and the switch is offered only when nothing else was found.

Policy (user, 2026-12-02): **one GPIO feature on at a time**, whatever the pins.
`refusal(feature)` is the single place that says no; every "on" goes through it.
FM TX (GPIO 4) runs only with nothing on the header, and switching it on turns
the Blinkt off first (user, 2026-12-02: safety), rather than being refused.
New boards and features (Codec Zero) register here.
"""

from __future__ import annotations

import time
from pathlib import Path
from typing import Callable

HAT_DIR = Path("/proc/device-tree/hat")

RADIO_BOARDS = ("dabboard", "si4705")
LABELS = {
    "dabboard": "DABBoard FM tuner",
    "si4705": "Si4705 FM tuner",
    "blinkt": "Blinkt LED meter",
    "fmtx": "FM transmitter",
}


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
    ) -> None:
        self.radio = radio
        self._radio_active = radio_active
        self._leds_on = leds_on
        self._fmtx_on = fmtx_on
        self.hat = ""
        self.scanned_at = 0.0

    # --- detection ---------------------------------------------------------

    def scan(self) -> dict:
        """Probe the header. A configured tuner is checked through its own bus;
        one that is gone is switched off here. The probe stands down while the
        tuner runs (its result is then kept from the last scan)."""
        self.hat = _hat_product()
        self.radio.detect(others=bool(self.hat))
        try:
            self.radio.retire_missing()
        except (OSError, ValueError) as exc:
            print(f"gpio: could not switch the missing tuner off: {exc}", flush=True)
        self.scanned_at = time.time()
        return self.summary()

    def detected(self) -> list[str]:
        found = []
        if self.radio.fitted and self.radio.fitted_board:
            found.append(self.radio.fitted_board)
        if self.hat:
            found.append(f"hat:{self.hat}")
        return found

    # --- policy ------------------------------------------------------------

    def active(self) -> str | None:
        """The GPIO feature that is on, if any. The radio counts from the moment
        its option or its config.txt block is set, as the board boots with it."""
        if self._radio_active():
            return self.radio.board
        if self._fmtx_on():
            return "fmtx"
        if self._leds_on():
            return "blinkt"
        return None

    def blinkt_offered(self) -> bool:
        return not self.detected() and self.active() in (None, "blinkt")

    def fmtx_offered(self) -> bool:
        """Only on an empty header; the Blinkt gives way to it."""
        return not self.detected() and self.active() in (None, "blinkt", "fmtx")

    def refusal(self, feature: str) -> str:
        """Why `feature` may not be switched on now, or "" if it may."""
        current = self.active()
        if current and current != feature and not (feature == "fmtx" and current == "blinkt"):
            return f"{LABELS.get(current, current)} is on. Turn it off first: only one GPIO feature at a time"
        if feature == "fmtx":
            found = self.detected()
            if found:
                name = LABELS.get(found[0], found[0].removeprefix("hat:"))
                return f"{name} is on the header. The FM transmitter only runs with nothing fitted"
        if feature == "blinkt":
            found = self.detected()
            if found:
                name = LABELS.get(found[0], found[0].removeprefix("hat:"))
                return f"{name} is on the header, so the Blinkt isn't offered"
        if feature in RADIO_BOARDS and self.radio.fitted is False and current != feature:
            return "No FM tuner answered on the header. Fit it with the power off, then Scan again"
        return ""

    def summary(self) -> dict:
        return {
            "detected": [
                {"id": d, "label": LABELS.get(d, d.removeprefix("hat:"))} for d in self.detected()
            ],
            "active": self.active(),
            "blinkt_offered": self.blinkt_offered(),
            "fmtx_offered": self.fmtx_offered(),
            "tuner_probe": self.radio.fitted,  # True / False / None (not asked)
            "tuner_board": self.radio.fitted_board,
            "tuner_chip": self.radio.chip_info,
            "scanned_at": self.scanned_at,
            # Switched off this run because it did not answer; and a tuner whose
            # overlay this boot still loaded (pins free after a reboot).
            "retired": self.radio.retired,
            "reboot_frees": self.radio.pins_held(),
        }
