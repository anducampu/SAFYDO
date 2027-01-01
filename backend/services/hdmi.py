"""HDMI as an output (docs/hdmi.md): is a screen connected, what can it do, and
the picture, sound and signal the user asked for.

Off until switched on in Settings -> Hardware. No display driver: the full one
(KMS) reserves 256 MB of memory. The firmware gives a plain framebuffer, tells
the screen's description (EDID) through its mailbox, and plays HDMI sound
through snd_bcm2835. A screen pulls the HDMI_HPD_N pin low, which is read
straight from the GPIO registers.

  picture  audio-player-hdmi.service draws "now playing" (scripts/hdmi_screen.py)
  sound    one more wired card, by wired.py's rules
  neither  no signal at all

HDMI carries sound only inside a video signal, so with sound alone the screen
gets a black picture. The resolution is the firmware's, set at boot: a block in
config.txt, and a restart when it changes.
"""

from __future__ import annotations

import mmap
import os
import re
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from backend.services import wired
from backend.textsafe import display

BEGIN, END = "# BEGIN SAFYDO HDMI", "# END SAFYDO HDMI"
UNIT = "audio-player-hdmi.service"
CHOICES = ("auto", "1080p", "720p")
MIN_DB, MAX_DB = -60.0, 0.0
POLL_S = 1.0
SETTLE = 3  # the pin must say the same this many times
EDID_RETRY_S = 3.0  # the description did not read well: again after this
EDID_TRIES = 5  # ... this often, then make do with what there is
SLEEP_S = 600.0  # nothing playing this long: the screen may sleep
EDID_TAG = 0x00030020
# (width, height) -> (hdmi_group, hdmi_mode): 1 = TV timings, 2 = monitor timings.
MONITOR_MODES = {
    (800, 600): 9, (1024, 768): 16, (1280, 720): 85, (1280, 768): 23, (1280, 800): 28, (1280, 1024): 35,
    (1360, 768): 39, (1366, 768): 81, (1400, 1050): 42, (1440, 900): 47, (1600, 900): 83, (1600, 1200): 51,
    (1680, 1050): 58, (1920, 1080): 82,
}
TV_MODES = {(1920, 1080): 16, (1280, 720): 4}
_hpd: tuple[mmap.mmap, int] | None = None


# --- the screen ----------------------------------------------------------------


def hpd_line(names: bytes) -> int | None:
    """The GPIO the board has the hot-plug wire on, from the device tree."""
    for i, name in enumerate(names.split(b"\0")):
        if name.startswith(b"HDMI_HPD"):
            return i
    return None


def plugged() -> bool:
    """A screen is connected (the pin is low). False when it can't be read."""
    global _hpd
    try:
        if _hpd is None:
            line = hpd_line(next(Path("/proc/device-tree/soc").glob("gpio@*/gpio-line-names")).read_bytes())
            if line is None:
                return False
            fd = os.open("/dev/gpiomem", os.O_RDONLY | os.O_SYNC)
            try:
                _hpd = (mmap.mmap(fd, 4096, mmap.MAP_SHARED, mmap.PROT_READ), line)
            finally:
                os.close(fd)
        regs, line = _hpd
        return not struct.unpack_from("<I", regs, 0x34 + 4 * (line // 32))[0] >> (line % 32) & 1
    except (OSError, StopIteration, ValueError):
        return False


def _run(*cmd: str, timeout: float = 10) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, errors="replace", timeout=timeout, check=False).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def mailbox_block(text: str) -> bytes | None:
    """One EDID block from vcmailbox's answer: 5 words of header, block number,
    status (0 = good), then the 128 bytes as little-endian words."""
    words = re.findall(r"0x([0-9a-fA-F]{8})", text)
    if len(words) < 39 or int(words[6], 16) != 0:
        return None
    data = b"".join(struct.pack("<I", int(w, 16)) for w in words[7:39])
    return data if sum(data) % 256 == 0 else None


def read_edid() -> bytes:
    out = b""
    count = 1
    n = 0
    while n < min(count, 4):
        block = mailbox_block(_run("vcmailbox", hex(EDID_TAG), "136", "136", str(n), "0", *["0"] * 32))
        if block is None:
            break
        if n == 0:
            if block[:8] != b"\x00\xff\xff\xff\xff\xff\xff\x00":
                break
            count = 1 + block[126]
        out += block
        n += 1
    return out


def complete(edid: bytes) -> bool:
    """All its blocks arrived; the sound flag is in the second one."""
    return len(edid) >= 128 * min(1 + edid[126], 4) if len(edid) >= 128 else False


def parse_edid(edid: bytes) -> dict:
    """name, native width/height/hz, tv modes it takes, and whether it takes sound."""
    out: dict[str, Any] = {"name": "", "width": 0, "height": 0, "hz": 0, "vics": [], "audio": False}
    if len(edid) < 128:
        return out
    for at in (54, 72, 90, 108):
        d = edid[at:at + 18]
        clock = struct.unpack_from("<H", d)[0]
        if clock and not out["width"]:
            w, hb = d[2] | (d[4] & 0xF0) << 4, d[3] | (d[4] & 0x0F) << 8
            h, vb = d[5] | (d[7] & 0xF0) << 4, d[6] | (d[7] & 0x0F) << 8
            if w and h:
                out["hz"] = round(clock * 10000 / ((w + hb) * (h + vb)))
                out["width"], out["height"] = w, h * 2 if d[17] & 0x80 else h
        elif not clock and d[3] == 0xFC:
            out["name"] = display(d[5:18].split(b"\n")[0].decode("latin-1").strip(), 40)
    for at in range(128, len(edid) - 127, 128):
        ext = edid[at:at + 128]
        if ext[0] != 2:
            continue
        out["audio"] = out["audio"] or bool(ext[3] & 0x40)
        i, end = 4, min(ext[2], 127)
        while i < end:
            tag, n = ext[i] >> 5, ext[i] & 0x1F
            if tag == 2:
                out["vics"] += [v & 0x7F if 129 <= v <= 192 else v for v in ext[i + 1:i + 1 + n]]
            i += 1 + n
    return out


def choose_mode(choice: str, screen: dict) -> tuple[int, int, int, int] | None:
    """(width, height, hdmi_group, hdmi_mode) for the setting, None = leave it
    to the firmware. Automatic is the screen's own resolution up to 1080p; a
    bigger one (1440p, 4K) gets 1080p."""
    size = {"1080p": (1920, 1080), "720p": (1280, 720)}.get(choice)
    if size is None:
        size = (screen.get("width") or 0, screen.get("height") or 0)
        if not size[0]:
            return None
        if size[0] > 1920 or size[1] > 1200:
            size = (1920, 1080)
    if TV_MODES.get(size) in (screen.get("vics") or ()):
        return (*size, 1, TV_MODES[size])
    return (*size, 2, MONITOR_MODES[size]) if size in MONITOR_MODES else None


def boot_lines(mode: tuple[int, int, int, int] | None, audio: bool) -> list[str]:
    """Force the output on, so a screen plugged in later works without a restart."""
    out = ["hdmi_force_hotplug=1", "disable_overscan=1"]
    if mode:
        out += [f"hdmi_group={mode[2]}", f"hdmi_mode={mode[3]}"]
    return out + (["hdmi_drive=2"] if audio else [])


def with_block(text: str, lines: list[str]) -> str:
    """config.txt with our block replaced; no lines = without it."""
    text = re.sub(rf"(?ms)^{BEGIN}\n.*?^{END}\n?", "", text)
    if not lines:
        return text
    if text and not text.endswith("\n"):
        text += "\n"
    return text + "\n".join([BEGIN, "[all]", *lines, END]) + "\n"


def _config_txt() -> str | None:
    return next((p for p in ("/boot/firmware/config.txt", "/boot/config.txt") if os.path.exists(p)), None)


def read_boot() -> str:
    """Our block in config.txt as it stands, "" without one."""
    try:
        text = Path(_config_txt() or "").read_text(errors="surrogateescape")
    except OSError:
        return ""
    found = re.search(rf"(?ms)^{BEGIN}\n.*?^{END}", text)
    return found.group() if found else ""


def write_boot(lines: list[str]) -> bool:
    """True when config.txt changed. It is on FAT: a synced copy, then a rename."""
    path = _config_txt()
    if path is None:
        raise OSError("config.txt not found")
    text = Path(path).read_text(errors="surrogateescape")
    new = with_block(text, lines)
    if new == text:
        return False
    tmp = f"{path}.new"
    with open(tmp, "w", errors="surrogateescape") as fh:
        fh.write(new)
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    os.sync()
    return True


def picture_size() -> tuple[int, int]:
    try:
        w, h = Path("/sys/class/graphics/fb0/virtual_size").read_text().strip().split(",")
        return int(w), int(h)
    except (OSError, ValueError):
        return 0, 0


# --- the service -----------------------------------------------------------------


class Hdmi:
    def __init__(self, cfg_get: Callable, cfg_set: Callable, output_changed: Callable[[], None],
                 is_playing: Callable[[], bool]) -> None:
        self._cfg_get, self._cfg_set = cfg_get, cfg_set
        self._output_changed = output_changed
        self._is_playing = is_playing
        self._lock = threading.RLock()
        self._thread: threading.Thread | None = None
        self.connected = False
        self.screen: dict = {}
        self._known = False  # the pin has settled once; until then leave all as it is
        self._edid_tries = 0  # left; 0 = the description is settled
        self._edid_at = 0.0
        self._booted_with = ""  # our config.txt block as the firmware read it
        self._pin: list[bool] = []
        self._played_at = time.monotonic()
        self._signal: bool | None = None  # what we last asked the firmware for
        self._drawing: bool | None = None
        self._mixer_card = ""
        self.last_error = ""
        self._failed, self._watch_error = 0, ""

    def settings(self) -> dict:
        res = str(self._cfg_get("hdmi.resolution") or "auto")
        try:
            level = max(MIN_DB, min(MAX_DB, float(self._cfg_get("hdmi.level_db") or 0)))
        except (TypeError, ValueError):
            level = 0.0
        return {
            "picture": wired.flag(self._cfg_get("hdmi.picture")),
            "sound": wired.flag(self._cfg_get("hdmi.sound")),
            "resolution": res if res in CHOICES else "auto",
            "level_db": level,
        }

    @staticmethod
    def validate(changes: dict) -> dict:
        out: dict[str, Any] = {}
        for key, value in changes.items():
            if key in ("picture", "sound"):
                if not isinstance(value, bool):
                    raise ValueError(f"{key} must be true or false")
                out[key] = value
            elif key == "resolution":
                if value not in CHOICES:
                    raise ValueError(f"resolution must be one of {', '.join(CHOICES)}")
                out[key] = value
            elif key == "level_db":
                try:
                    number = float(value)
                except (TypeError, ValueError):
                    raise ValueError("level_db must be a number") from None
                if not MIN_DB <= number <= MAX_DB:
                    raise ValueError(f"level_db must be {MIN_DB:g} to {MAX_DB:g}")
                out[key] = round(number, 1)
            else:
                raise ValueError(f"unknown setting {key}")
        return out

    def update(self, changes: dict) -> dict:
        clean = self.validate(changes)
        with self._lock:
            before = self.settings()
            if clean.get("sound") and not before["sound"] and not (self.connected and self.screen.get("audio")):
                raise ValueError("this screen does not take sound" if self.connected else "no screen is connected")
            for key, value in clean.items():
                self._cfg_set(f"hdmi.{key}", ("true" if value else "false") if isinstance(value, bool) else str(value))
            self._played_at = time.monotonic()  # a screen just switched on is awake
            if clean.keys() - {"level_db"}:
                self._apply_boot()
            self._apply()
            self.apply_mixer()
            after = self.settings()
        if before["sound"] != after["sound"]:
            self._output_changed()  # outside the lock: it takes the outputs' own
        return self.state()

    # --- boot settings ---------------------------------------------------------

    def _wanted_mode(self) -> tuple[int, int, int, int] | None:
        return choose_mode(self.settings()["resolution"], self.screen)

    def _apply_boot(self) -> None:
        s = self.settings()
        if not (s["picture"] or s["sound"]):
            lines: list[str] = []
        elif self.screen.get("width") or s["resolution"] != "auto":
            lines = boot_lines(self._wanted_mode(), bool(self.screen.get("audio") or s["sound"]))
        elif read_boot():
            return  # no description to go by: keep what is there
        else:
            lines = boot_lines(None, s["sound"])
        try:
            write_boot(lines)
        except OSError as exc:
            self.last_error = f"boot settings: {exc}"[:200]

    def restart_needed(self) -> bool:
        """The picture is not the size the screen should get."""
        s = self.settings()
        if not self.connected or not (s["picture"] or s["sound"]):
            return False
        mode = self._wanted_mode()
        if mode is not None:
            return picture_size() != mode[:2]
        # A size without a mode of its own: the firmware finds it at its start,
        # so only new boot settings are a reason to ask, never the size alone.
        return picture_size() != self._native() and read_boot() != self._booted_with

    def _native(self) -> tuple[int, int]:
        return self.screen.get("width") or 0, self.screen.get("height") or 0

    def _remember_boot(self) -> None:
        """/run is empty after a restart: the first look is what the firmware got."""
        mark = wired.RUN / "hdmi_boot"
        try:
            self._booted_with = mark.read_text(errors="surrogateescape")
        except OSError:
            self._booted_with = read_boot()
            try:
                wired.RUN.mkdir(parents=True, exist_ok=True)
                mark.write_text(self._booted_with, errors="surrogateescape")
            except OSError:
                pass

    # --- signal, picture, level --------------------------------------------------

    def _asleep(self) -> bool:
        return time.monotonic() - self._played_at > SLEEP_S

    def _apply(self) -> None:
        if not self._known:
            return  # after a backend restart the screen plays on meanwhile
        s = self.settings()
        # With sound on it stays: a screen needs seconds to come back, and the
        # start of the music would be lost.
        signal = self.connected and (s["sound"] or (s["picture"] and not self._asleep()))
        if signal != self._signal:
            _run("vcgencmd", "display_power", "1" if signal else "0")
            self._signal = signal
        draw = signal and s["picture"]
        if draw != self._drawing:
            # A stopped picture leaves the screen black (hdmi_screen.py's end).
            _run("systemctl", "start" if draw else "stop", UNIT, timeout=20)
            self._drawing = draw

    def apply_mixer(self) -> None:
        with self._lock:
            card = wired.hdmi_card()
            self._mixer_card = card or ""
            if card is None:
                return
            from backend.services import main_volume  # noqa: PLC0415

            main = main_volume.wired_db(self._cfg_get)  # None: 0 %
            silent = main is None
            level = max(-100.0, self.settings()["level_db"] + (main or 0.0))
            try:
                for what in (f"{level:g}dB", "mute" if silent else "unmute"):
                    subprocess.run(["amixer", "-q", "-c", card, "sset", "PCM", "--", what],
                                   capture_output=True, timeout=10, check=False)
            except (OSError, subprocess.SubprocessError) as exc:
                self.last_error = f"mixer: {exc}"[:200]

    # --- watching ------------------------------------------------------------------

    def check(self) -> None:
        with self._lock:
            self._pin = [*self._pin[-(SETTLE - 1):], plugged()]
            steady = len(self._pin) == SETTLE and len(set(self._pin)) == 1
            if steady and (self._pin[0] != self.connected or not self._known):
                self._changed(self._pin[0])
            elif self._edid_tries and time.monotonic() >= self._edid_at:
                self._look()
            if self._is_playing():
                self._played_at = time.monotonic()
            self._apply()
            if self.settings()["sound"] and (wired.hdmi_card() or "") != self._mixer_card:
                self.apply_mixer()

    def _changed(self, connected: bool) -> None:
        self.connected, self._known = connected, True
        self.screen = {}
        self._signal = None  # ask again: the firmware may have its own idea
        self._played_at = time.monotonic()
        self._edid_tries = EDID_TRIES if connected else 0
        if connected:
            self._look()
        else:
            self._say_sound("0")
            print("hdmi: no screen", flush=True)

    @staticmethod
    def _say_sound(word: str) -> None:
        wired.RUN.mkdir(parents=True, exist_ok=True)
        wired.HDMI_SCREEN.write_text(word)  # wired.py: may sound go there

    def _look(self) -> None:
        """Read the screen's description. Some answer only seconds after they
        were plugged in, so what it says about sound waits for a whole one."""
        edid = read_edid()
        self.screen = parse_edid(edid)
        self._edid_tries = 0 if complete(edid) else self._edid_tries - 1
        self._edid_at = time.monotonic() + EDID_RETRY_S
        if not self._edid_tries:
            self._say_sound("audio" if self.screen["audio"] else "1")
            print(f"hdmi: {self.screen['name'] or 'a screen'} {self.screen['width']}x{self.screen['height']}"
                  f"{', takes sound' if self.screen['audio'] else ''}", flush=True)
            self._apply_boot()  # another screen may want another resolution

    def start(self) -> None:
        if self._thread is not None:
            return
        try:
            wired.HDMI_SCREEN.unlink()  # read the screen anew
        except OSError:
            pass
        self._remember_boot()

        def loop() -> None:
            while True:
                self._watch()
                time.sleep(POLL_S)

        self._thread = threading.Thread(target=loop, daemon=True, name="hdmi")
        self._thread.start()

    def _watch(self) -> None:
        """One look. What fails once (the player restarting) is not worth a
        message; what keeps failing is shown for as long as it does."""
        try:
            self.check()
            self._failed, self._watch_error = 0, ""
        except Exception as exc:  # noqa: BLE001 - keep watching
            self._failed += 1
            if self._failed >= 3:
                self._watch_error = f"{type(exc).__name__}: {exc}"[:200]

    def state(self) -> dict:
        s = self.settings()
        now = picture_size()
        return {
            "connected": self.connected,
            "name": self.screen.get("name", ""),
            "native": [self.screen.get("width", 0), self.screen.get("height", 0)],
            "takes_sound": bool(self.screen.get("audio")),
            "picture": s["picture"],
            "sound": s["sound"],
            "resolution": s["resolution"],
            "now": list(now),
            "wanted": list((self._wanted_mode() or self._native())[:2]),
            "restart_needed": self.restart_needed(),
            "asleep": s["picture"] and not s["sound"] and self._asleep(),
            "playing": s["sound"] and wired.hdmi_sink(self._cfg_get) is not None,
            "db": s["level_db"],
            "range": {"min": MIN_DB, "max": MAX_DB, "step": 1},
            "error": self.last_error or self._watch_error,
        }
