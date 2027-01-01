"""USB sound card as an output (docs/usb-audio.md): which one, its level and balance.

Off until switched on in Settings -> Hardware. Cards are recognised by their USB
id (vendor:product), so the choice survives another port and a reboot; ALSA's
own card number and name do not. Where the sound goes is wired.py's and
outputs.py's; this is the card's own mixer. Many USB DACs have no mixer at all:
then there is no level or balance here, and the main volume (mpv's) still works.
"""

from __future__ import annotations

import re
import subprocess
import threading
from typing import Any, Callable

from backend.services import wired
from backend.services.codec_zero import pan_gains, _side_db
from backend.services.wired import MIN_DB, parse_mixer
from backend.textsafe import display

DEFAULTS: dict[str, Any] = {"enabled": False, "device": "", "level_db": 0.0, "pan": 0, "rate": 0, "bits": 0}


def playing_now(card: dict) -> dict | None:
    """The rate and bit depth the card runs at this moment; None while silent."""
    text = wired._read(wired.ASOUND / f"card{card['index']}" / f"pcm{card['dev']}p" / "sub0" / "hw_params")
    rate, fmt = re.search(r"(?m)^rate: (\d+)", text), re.search(r"(?m)^format: (\S+)", text)
    if not rate or not fmt:
        return None
    return {"rate": int(rate.group(1)), "bits": wired.FORMAT_BITS.get(fmt.group(1))}


class UsbAudio:
    def __init__(self, cfg_get: Callable, cfg_set: Callable, output_changed: Callable[[], None]) -> None:
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        self._output_changed = output_changed
        self._lock = threading.RLock()
        self._mixers: dict[tuple[str, str], dict | None] = {}  # (card number, USB id)
        self.last_error = ""

    def settings(self) -> dict:
        out = dict(DEFAULTS)
        out["enabled"] = wired.flag(self._cfg_get("usb_audio.enabled"))
        out["device"] = str(self._cfg_get("usb_audio.device") or "").strip().lower()
        for key, cast in (("level_db", float), ("pan", lambda v: int(round(float(v))))):
            try:
                out[key] = cast(self._cfg_get(f"usb_audio.{key}"))
            except (TypeError, ValueError):
                pass
        for key in ("rate", "bits"):
            out[key] = wired._int(self._cfg_get(f"usb_audio.{key}"))
        out["pan"] = max(-100, min(100, out["pan"]))
        return out

    def _validate(self, changes: dict) -> dict:
        out: dict[str, Any] = {}
        for key, value in changes.items():
            if key == "enabled":
                if not isinstance(value, bool):
                    raise ValueError("enabled must be true or false")
                out[key] = value
            elif key == "device":
                if not isinstance(value, str) or not re.fullmatch(r"([0-9a-f]{4}:[0-9a-f]{4})?", value.lower()):
                    raise ValueError("device must be a USB id like 1234:abcd")
                out[key] = value.lower()
            elif key in ("level_db", "pan"):
                lo, hi = (MIN_DB, 30) if key == "level_db" else (-100, 100)
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be a number") from None
                if not lo <= number <= hi:
                    raise ValueError(f"{key} must be {lo:g} to {hi:g}")
                out[key] = round(number, 1) if key == "level_db" else int(round(number))
            elif key in ("rate", "bits"):
                # 0 = automatic. What this card has is usb_choice's to judge.
                allowed = wired.RATES if key == "rate" else (16, 24, 32)
                if isinstance(value, bool) or not str(value).isdigit() or int(value) not in (0, *allowed):
                    raise ValueError(f"{key} must be 0 (automatic) or one of {', '.join(map(str, allowed))}")
                out[key] = int(value)
            else:
                raise ValueError(f"unknown setting {key}")
        return out

    def update(self, changes: dict) -> dict:
        clean = self._validate(changes)
        with self._lock:
            before = self.settings()
            # Switched on without a choice: remember the card that is there, so
            # another one plugged in later does not take over.
            if clean.get("enabled") and not clean.get("device", before["device"]):
                found = wired.pick_usb(wired.usb_cards(), "")
                if found:
                    clean["device"] = found["usbid"]
            for key, value in clean.items():
                self._cfg_set(f"usb_audio.{key}", ("true" if value else "false") if isinstance(value, bool) else str(value))
            after = self.settings()
            self.apply_mixer()
        if any(before[k] != after[k] for k in ("enabled", "device", "rate", "bits")):
            self._output_changed()  # outside the lock: it takes the outputs' own
        return self.state()

    # --- mixer ---------------------------------------------------------------

    def mixer(self, card: dict | None) -> dict | None:
        if card is None:
            return None
        key = (card["index"], card["usbid"])
        if key not in self._mixers:
            try:
                proc = subprocess.run(
                    ["amixer", "-c", card["id"], "contents"],
                    capture_output=True, text=True, errors="replace", timeout=10, check=False,
                )
            except (OSError, subprocess.SubprocessError):
                return None
            # A failure is kept too (None, cleared when cards change): a card
            # amixer cannot read was re-forked on every state() poll.
            self._mixers[key] = parse_mixer(proc.stdout) if proc.returncode == 0 else None
        return self._mixers[key]

    def plugged(self) -> None:
        """The cards changed: forget what was read and set the level again."""
        self._mixers.clear()
        self.apply_mixer()

    def apply_mixer(self, pan: int | None = None) -> None:
        """The saved level and balance on the card (`pan`: for the channel test)."""
        with self._lock:
            card = wired.usb_card(self._cfg_get)
            mixer = self.mixer(card)
            if card is None or mixer is None:
                return
            from backend.services import main_volume  # noqa: PLC0415

            s = self.settings()
            # The main volume, while the FM transmitter is on (main_volume.py).
            main = main_volume.wired_db(self._cfg_get)
            wanted = s["level_db"] + (main or 0.0)
            # The slider stops at MIN_DB; the main volume may go on to the
            # card's own bottom before the card is muted.
            floor = min(mixer["min"], mixer.get("floor", mixer["min"])) if main else mixer["min"]
            silent = main is None or wanted < floor
            level = max(floor, min(mixer["max"], wanted))
            sides = pan_gains(s["pan"] if pan is None else pan) if mixer["stereo"] else (1.0,)
            dbs = [_side_db(level, g, floor) for g in sides]
            volume = ",".join(f"{floor if db is None else min(mixer['max'], db):g}dB" for db in dbs)
            cmd = ["amixer", "-q", "-c", card["id"], "sset", f"{mixer['control']},{mixer['index']}", "--", volume]
            try:
                proc = subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=10, check=False)
                # Its own step: a control without a switch refuses "unmute"/"mute".
                subprocess.run(cmd[:-2] + ["mute" if silent else "unmute"], capture_output=True, timeout=10, check=False)
                self.last_error = "" if proc.returncode == 0 else display(f"mixer: {proc.stderr.strip()[:200]}")
            except (OSError, subprocess.SubprocessError) as exc:
                self.last_error = f"mixer: {exc}"[:200]

    # --- state ---------------------------------------------------------------

    def state(self) -> dict:
        s = self.settings()
        cards = wired.usb_cards()
        chosen = wired.pick_usb(cards, s["device"])
        mixer = self.mixer(chosen)
        rate, fmt = wired.usb_choice(chosen, s["rate"], s["bits"]) if chosen else (0, "")
        return {
            "cards": [
                {"usbid": c["usbid"], "name": display(c["name"]), "formats": wired.usb_formats(c["stream"])} for c in cards
            ],
            "enabled": s["enabled"],
            "device": s["device"],
            "present": chosen is not None,
            "playing": s["enabled"] and chosen is not None,
            "name": display(chosen["name"]) if chosen else "",
            "db": max(mixer["min"], min(mixer["max"], s["level_db"])) if mixer else s["level_db"],
            "range": {"min": mixer["min"], "max": mixer["max"], "step": 1} if mixer else None,
            "pan": s["pan"],
            # What is in force: a choice this card does not have shows as automatic.
            "rate": rate,
            "bits": wired.FORMAT_BITS.get(fmt, 0) if s["bits"] else 0,
            "now": playing_now(chosen) if chosen else None,
            "can_pan": bool(mixer and mixer["stereo"]),
            "error": self.last_error,
        }
