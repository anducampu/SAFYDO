"""Inky pHAT e-paper: settings, detection, on/off and when to refresh.

The panel itself (probe, commands, picture) is inky_panel.py. This part decides
*when*: a colour refresh flashes for ~20 s and wears the glass, so the
card is drawn only when *what we listen to* changes: another station, frequency,
link or file. Song titles of a station never cause a refresh, so none is shown.

- The new source has to hold for its settle time first (zapping draws once).
- Stopping shows the idle card only after a minute; starting the same source
  again within it draws nothing.
- Another source may follow after SOURCE_GAP_S; the next file of a folder or
  playlist waits `refresh_min` minutes, as those change by themselves.
- What is on the glass is remembered in SHOWN_FILE: the picture survives a
  power cut, so a reboot onto the same station draws nothing either.
- An unchanged picture is redrawn once a day.

Header rules: the pHAT covers all 40 pins and runs alone (gpio_boards.py).
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Callable

from backend.services import inky_panel
from backend.services.ledmatrix import _config_path

LAYOUTS = ("day", "night")
LAYOUT_LABELS = {"day": "Light", "night": "Dark"}
REFRESH_CHOICES = (3, 5, 10, 30)
ROTATIONS = (0, 180)
SOURCE_GAP_S = 60
SHOWN_FILE = Path("/var/lib/audio-player/inky_shown.json")
DAILY_S = 24 * 3600
RETRY_S = 600
HELPER_TIMEOUT_S = 120

BEGIN = "# BEGIN SAFYDO INKY"
END = "# END SAFYDO INKY"
BLOCK = f"{BEGIN}\n[all]\ndtparam=spi=on\n{END}\n"
_BLOCK_RE = re.compile(rf"(?ms)^{re.escape(BEGIN)}\n.*?^{re.escape(END)}\n?")


def set_boot_block(on: bool, path: str | None = None) -> None:
    """SPI at boot, in config.txt (FAT: copy, sync, rename, sync)."""
    path = path or _config_path()
    if not path:
        raise OSError("config.txt not found")
    text = Path(path).read_text(errors="replace")
    new = _BLOCK_RE.sub("", text)
    if on:
        if new and not new.endswith("\n"):
            new += "\n"
        new += BLOCK
    if new == text:
        return
    tmp = f"{path}.new"
    with open(tmp, "w") as fh:
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.sync()


def _other_spi_users(path: str | None = None) -> bool:
    path = path or _config_path()
    if not path:
        return True
    try:
        body = _BLOCK_RE.sub("", Path(path).read_text(errors="replace"))
    except OSError:
        return True
    return any(line.strip().startswith("dtparam=spi=on") for line in body.splitlines())


def live_spi(on: bool) -> bool:
    """SPI on or off now, without a reboot. Returns whether it is there."""
    device = Path(inky_panel.SPIDEV)
    if on:
        if not device.exists():
            subprocess.run(["dtparam", "spi=on"], capture_output=True, timeout=20, check=False)
            subprocess.run(["modprobe", "spidev"], capture_output=True, timeout=10, check=False)
            for _ in range(20):
                if device.exists():
                    break
                time.sleep(0.1)
        return device.exists()
    if not _other_spi_users():
        try:
            out = subprocess.run(["dtoverlay", "-l"], capture_output=True, text=True, timeout=10, check=False).stdout
            m = re.search(r"(?m)^\s*(\d+):\s+dtparam\s+spi=on", out)
            if m:
                subprocess.run(["dtoverlay", "-r", m.group(1)], capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass
    return device.exists()


def gap(shown: dict | None, want: dict, track_s: float) -> float:
    """Shortest time after the last refresh before `want` may be drawn: longer
    when only the file within the same folder or playlist moved on."""
    if shown and want.get("group") and shown.get("group") == want["group"] and shown.get("key") != want["key"]:
        return track_s
    return SOURCE_GAP_S


def same(want: dict | None, shown: dict | None) -> bool:
    """The glass already shows this. The folder or playlist it plays from only
    sets the pace, it isn't a reason to draw."""
    return bool(want and shown) and all(want.get(k) == shown.get(k) for k in ("key", "layout", "rotation"))


def due(now: float, shown: dict | None, want: dict, since: float, last: float | None, track_s: float, settle: float) -> bool:
    """Is it time to refresh? `since`: when `want` last changed; `last`: when the
    glass was last refreshed, None when that is unknown."""
    if same(want, shown):
        return last is None or now - last >= DAILY_S
    return now - since >= settle and (last is None or now - last >= gap(shown, want, track_s))


class InkyService:
    def __init__(
        self,
        cfg_get: Callable[[str], object],
        cfg_set: Callable[[str, str], None],
        source: Callable[[], dict],
        card: Callable[[], dict],
    ) -> None:
        self._get, self._set = cfg_get, cfg_set
        # source(): {key, group, settle}, cheap, asked every 2 s. card(): the
        # whole picture description, asked once per refresh.
        self._source, self._card = source, card
        self.fitted: bool | None = None  # True sure / False nothing there / None not asked
        self.maybe = False               # a board holds GPIO 17, not sure it is an Inky
        self.info: dict = {}
        self.missing = False
        self.retired: str | None = None
        self.refreshing = False
        self.error = ""
        self._watch_error = ""  # apart: over as soon as a round goes well again
        self.refreshed_at = 0.0          # wall clock, for the UI
        self.seconds = 0.0
        self.allowed = True
        self.next_in = 0                 # seconds until a waiting picture may be drawn
        self._shown: dict | None = None
        self._last: float | None = None
        self._retry_at = 0.0
        self._panel = threading.Lock()   # one user of the pins at a time
        self._wake = threading.Event()
        self._stop = False

    # --- settings ---------------------------------------------------------

    def enabled(self) -> bool:
        return str(self._get("inky.enabled") or "false").lower() in ("true", "1", "yes")

    def _int(self, key: str, choices: tuple[int, ...], default: int) -> int:
        try:
            value = int(str(self._get(key)))
        except (TypeError, ValueError):
            return default
        return value if value in choices else default

    def settings(self) -> dict:
        layout = str(self._get("inky.layout") or "day")
        return {
            "enabled": self.enabled(),
            "layout": layout if layout in LAYOUTS else "day",
            "refresh_min": self._int("inky.refresh_min", REFRESH_CHOICES, 3),
            "rotation": self._int("inky.rotation", ROTATIONS, 0),
        }

    def yellow(self) -> bool:
        """The four-colour panel."""
        return self.info.get("version") in inky_panel.FOUR_COLOUR

    def state(self) -> dict:
        eeprom = self.info.get("eeprom")
        return {
            **self.settings(),
            "fitted": self.fitted,
            "maybe": self.maybe,
            "unsupported": bool(self.info.get("unsupported")),
            "size": f"{eeprom['width']}x{eeprom['height']}" if eeprom else "",
            "version": self.info.get("version"),
            "yellow": self.yellow(),
            "refreshing": self.refreshing,
            "next_in": self.next_in,
            "refreshed_at": self.refreshed_at,
            "seconds": self.seconds,
            "error": self.error or self._watch_error,
            "layouts": [{"id": k, "label": LAYOUT_LABELS[k]} for k in LAYOUTS],
            "refresh_choices": list(REFRESH_CHOICES),
            "rotations": list(ROTATIONS),
        }

    def update(self, changes: dict) -> None:
        clean = {}
        for key, choices in (("refresh_min", REFRESH_CHOICES), ("rotation", ROTATIONS)):
            if changes.get(key) is not None:
                try:
                    value = int(changes[key])
                except (TypeError, ValueError) as exc:
                    raise ValueError(f"{key} must be a number") from exc
                if value not in choices:
                    raise ValueError(f"{key} must be one of {', '.join(map(str, choices))}")
                clean[key] = str(value)
        if changes.get("layout") is not None:
            if changes["layout"] not in LAYOUTS:
                raise ValueError(f"layout must be one of {', '.join(LAYOUTS)}")
            clean["layout"] = changes["layout"]
        for key, value in clean.items():
            self._set(f"inky.{key}", value)
        self._wake.set()

    # --- detection ----------------------------------------------------------

    def holds_header(self) -> bool:
        """A board drives GPIO 17: no other probe may touch the header."""
        return bool(self.fitted or self.maybe)

    def detect(self, tuner_configured: bool = False) -> bool | None:
        if not self._panel.acquire(blocking=False):
            return self.fitted  # refreshing right now: it is there
        try:
            result = inky_panel.probe(
                may_reset=self.enabled() or inky_panel.USED_MARK.exists(),
                tuner_configured=tuner_configured,
            )
        finally:
            self._panel.release()
        if isinstance(result, dict):
            self.info = result
            self.fitted, self.maybe = (True if result["found"] else None), result["maybe"]
            self.missing = False
        else:
            self.info = {}
            self.fitted, self.maybe = result, False
            self.missing = result is False and self.enabled()
        return self.fitted

    def retire_missing(self) -> str | None:
        """On, but nothing drives BUSY any more (taken off): switch it off."""
        if not self.missing:
            return None
        self._set("inky.enabled", "false")
        set_boot_block(False)
        live_spi(False)
        self.missing = False
        self.retired = "inkyphat"
        print("inky: switched off, the panel no longer answers", flush=True)
        return "inkyphat"

    # --- on / off -------------------------------------------------------------

    def switch(self, on: bool) -> None:
        if on:
            if self.info.get("version") not in inky_panel.SIZES:
                raise RuntimeError("The panel's version isn't known. Scan again")
            set_boot_block(True)
            if not live_spi(True):
                raise RuntimeError("SPI did not come up (dtparam spi=on). Reboot to finish")
            self.allowed, self.error = True, ""
            self._retry_at = 0.0
            self._set("inky.enabled", "true")
            self._wake.set()
            return
        self._set("inky.enabled", "false")
        self._wake.set()  # the worker clears the glass, then lets SPI go

    # --- worker -----------------------------------------------------------------

    @staticmethod
    def _recent() -> float | None:
        """The last refresh, also one from before a backend restart or an off and
        on, so neither gets round the shortest interval."""
        try:
            age = time.time() - SHOWN_FILE.stat().st_mtime
        except OSError:
            return None
        return time.monotonic() - age if 0 <= age < DAILY_S else None

    def start(self) -> None:
        self._last, self._shown = self._recent(), self._load_shown()
        threading.Thread(target=self._run, daemon=True, name="inky").start()

    def stop(self) -> None:
        self._stop = True
        self._wake.set()

    def _helper(self, job: dict) -> dict:
        root = Path(__file__).resolve().parents[2]
        job = {**job, "version": self.info.get("version")}
        eeprom = self.info.get("eeprom") or {}
        job["lut"] = "red_ht" if eeprom.get("variant") == 1 else "red"
        try:
            proc = subprocess.run(
                ["nice", "-n", "10", sys.executable, "-m", "backend.services.inky_panel", "draw"],
                input=json.dumps(job), capture_output=True, text=True, errors="replace",
                timeout=HELPER_TIMEOUT_S, cwd=root, env={**os.environ, "LG_WD": "/run/audio-player"}, check=False,
            )
            return json.loads(proc.stdout.strip().splitlines()[-1])
        except subprocess.TimeoutExpired:
            return {"ok": False, "error": "The e-paper refresh took too long"}
        except (OSError, ValueError, IndexError) as exc:
            return {"ok": False, "error": f"The e-paper helper failed ({exc})"}

    def _refresh(self, job: dict) -> bool:
        with self._panel:
            self.refreshing = True
            try:
                out = self._helper(job)
            finally:
                self.refreshing = False
        self.error = "" if out.get("ok") else str(out.get("error") or "The e-paper refresh failed")
        if out.get("ok"):
            self.refreshed_at, self.seconds = time.time(), float(out.get("seconds") or 0)
        else:
            print(f"inky: {self.error}", flush=True)
        return bool(out.get("ok"))

    @staticmethod
    def _load_shown() -> dict | None:
        try:
            shown = json.loads(SHOWN_FILE.read_text())
        except (OSError, ValueError):
            return None
        return shown if isinstance(shown, dict) else None

    def _remember(self, shown: dict | None) -> None:
        """One small write per refresh. None: the glass is blank or unknown."""
        self._shown = shown
        try:
            if shown is None:
                SHOWN_FILE.unlink(missing_ok=True)
                return
            tmp = SHOWN_FILE.with_suffix(".new")
            tmp.write_text(json.dumps(shown))
            os.replace(tmp, SHOWN_FILE)
        except OSError:
            pass

    def _run(self) -> None:
        was_on = False
        want: dict | None = None
        since = 0.0
        while not self._stop:
            try:
                settings = self.settings()
                on = settings["enabled"] and self.allowed and self.info.get("version") in inky_panel.SIZES
                now = time.monotonic()
                if on:
                    was_on = True
                    src = self._source()
                    track_s = settings["refresh_min"] * 60
                    wish = {
                        "key": src["key"], "group": src.get("group") or "",
                        "layout": settings["layout"], "rotation": settings["rotation"],
                    }
                    if wish != want:
                        want, since = wish, now
                    if same(want, self._shown):
                        # The same file, now from its folder: the next one waits its turn.
                        self._shown = want
                    waiting = self._last is not None and not same(want, self._shown)
                    self.next_in = max(0, round(self._last + gap(self._shown, want, track_s) - now)) if waiting else 0
                    if now >= self._retry_at and due(
                        now, self._shown, want, since, self._last, track_s, src.get("settle", 8)
                    ):
                        shown = want
                        ok = self._refresh({
                            "picture": {**self._card(), "layout": shown["layout"]},
                            "rotation": shown["rotation"],
                        })
                        # A failed refresh counts too: the glass may have flashed.
                        self._last = time.monotonic()
                        self._retry_at = 0.0 if ok else self._last + RETRY_S
                        self._remember(shown if ok else None)
                elif was_on and not settings["enabled"]:
                    was_on = False
                    self._refresh({"blank": True})
                    self._remember(None)
                    self._last = time.monotonic()
                    if not self.enabled():  # not switched back on meanwhile
                        set_boot_block(False)
                        live_spi(False)
                self._watch_error = ""
            except Exception as exc:  # noqa: BLE001 — a display must not take anything down
                self._watch_error = str(exc)[:200]
            self._wake.wait(2.0 if was_on else 5.0)
            self._wake.clear()
