"""The main volume while the FM transmitter is on (docs/fm-tx.md, "Volume").

The transmitter's copy of the sound is taken after mpv (an ALSA tap), so mpv's
volume used to be the FM level too: the main slider changed what went on air.
While the transmitter is on ("split"), mpv stays at 100 % and the main volume
moves each other output's own level instead:

  USB sound card  its own mixer: usb_audio.level_db + main. A card without one
                  plays through a softvol stage (safydo_usbvol), control
                  SOFTVOL_CONTROL on the Loopback card.
  Codec Zero      the DA7213's line out and speaker gains: their dB + main.
  Bluetooth       the speaker's own volume while it follows the slider (as
                  before); otherwise bluealsa's software volume, together with
                  the balance (outputs.apply_bt_pan).

The FM level is FM TX -> Input volume (fmtx.volume) plus its Gain. With the
transmitter off nothing here acts: mpv's volume is the main volume as before.

Standard library only (wired.py's rule): the shell may import it.
"""

from __future__ import annotations

import math
import subprocess
from typing import Any, Callable

from backend.services import wired

SOFTVOL_CARD = "Loopback"
SOFTVOL_CONTROL = "SAFYDO USB"  # config/alsa/51-safydo-multi.conf, safydo_usbvol
SOFTVOL_MIN_DB = -90.0  # its value 0: silent enough to stand for "0 %"
SOFTVOL_STEP_DB = 0.5


def split() -> bool:
    """The transmitter is on: mpv at 100 %, the main volume on each output."""
    return wired.FMTX_MARK.exists()


def to_db(volume: Any) -> float | None:
    """mpv's own curve (cubic: 50 % = -18 dB, 20 % = -42 dB), so the slider
    feels as it did when mpv carried it. None = 0 % (silent)."""
    try:
        v = max(0.0, min(100.0, float(volume)))
    except (TypeError, ValueError):
        return 0.0
    if v <= 0:
        return None
    return 60 * math.log10(v / 100)


def level(cfg_get: Callable) -> int:
    """The main volume's stored value: wired outputs keep their own key."""
    key = "outputs.wired_volume" if wired.active(cfg_get) else "audio.volume"
    try:
        return max(0, min(100, int(float(cfg_get(key)))))
    except (TypeError, ValueError):
        return 60 if key.startswith("outputs") else 80


def wired_db(cfg_get: Callable) -> float | None:
    """What a wired output adds to its own level: 0 dB unless split."""
    if not split():
        return 0.0
    return to_db(level(cfg_get))


def softvol_value(db: float | None) -> int:
    top = int(round(-SOFTVOL_MIN_DB / SOFTVOL_STEP_DB))
    if db is None:
        return 0
    return max(0, min(top, int(round((db - SOFTVOL_MIN_DB) / SOFTVOL_STEP_DB))))


def set_softvol(db: float | None) -> bool:
    """The softvol stage's level. False while the control does not exist yet
    (ALSA makes it when the stage is first opened): call again later."""
    v = softvol_value(db)
    try:
        proc = subprocess.run(
            ["amixer", "-q", "-c", SOFTVOL_CARD, "cset", f"name={SOFTVOL_CONTROL}", f"{v},{v}"],
            capture_output=True, timeout=10, check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0
