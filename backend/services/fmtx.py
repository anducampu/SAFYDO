"""FM transmitter on GPIO 4 (txengine, GPL-3.0). See docs/fm-tx.md.

Audio path, mpv keeping its single output (scripts/mpv_daemon.sh):
  - with a Bluetooth speaker: mpv -> ALSA safydo_fmtx (file tap) -> speaker,
    and a copy through scripts/fmtx_tap.py into FIFO (paced by Bluetooth);
  - without one (Bluetooth off, or no speaker connected): the same tap in front
    of the snd-aloop loopback card (a timed device), mpv fixed at 48 kHz S16.
txengine runs in audio-player-fmtx.service (scripts/fmtx_run.sh), which takes
its flags from `python3 -m backend.services.fmtx args`: one validator for the
launcher and the API.

Switching it on is a /run marker, gone after a reboot: the box only goes back
on the air by itself when `fmtx.on_boot` says so. Power is the lowest drive
strength (2 mA) unless the user raises it.
"""

from __future__ import annotations

import math
import os
import re
import socket
import subprocess
import sys
import threading
import time
import unicodedata
from pathlib import Path
from typing import Any, Callable

RUN_DIR = Path(os.environ.get("RUN_DIR", "/run/audio-player"))
ON_MARK = RUN_DIR / "fmtx_on"
FIFO = RUN_DIR / "fmtx.fifo"
CTL_SOCK = RUN_DIR / "fmtx.sock"
STATUS_FILE = RUN_DIR / "fmtx.status"
LEVEL_FILE = RUN_DIR / "fmtx.level"  # written by fmtx_tap.py, 10 Hz: the input meter
RATE_FILE = RUN_DIR / "fmtx.rate"  # written by fmtx_tap.py: "<rate> <channels>"
STARTED_FILE = RUN_DIR / "fmtx.started"  # written by fmtx_run.sh: what txengine got
UNIT = "audio-player-fmtx.service"
TXENGINE = Path("/usr/local/bin/txengine")
BOOT_CONFIG = Path("/boot/firmware/config.txt")

DEFAULTS: dict[str, Any] = {
    "on_boot": False,
    "frequency_mhz": 87.6,
    "power": 0,
    "ppm": "auto",
    "deviation": 75000,
    "preemph": "eu",
    "stereo": "auto",
    "pilot": 6750,
    "rds": True,
    "rds_level": 2000,
    "ps": "SAFYDO",
    "pi": "5AF0",
    "pty": 0,
    "rt_mode": "now_playing",
    "rt": "",
    "gain_db": 0.0,
    # The input volume (0-100 %), on top of gain_db. Since 2026-12-19 the
    # main volume never reaches the transmitter (main_volume.py), so this is
    # the FM level; 0 is txengine's floor (-60 dB), as good as silent.
    "volume": 100,
    "limiter": True,
    "cutoff": 15000,
    "notice_accepted_at": "",
}

# Applied while transmitting, through the control socket. Everything else
# needs txengine restarted (about half a second of silence).
LIVE_KEYS = {"rds", "rds_level", "ps", "pi", "pty", "rt_mode", "rt", "gain_db", "volume"}
GAIN_LIMITS = (-60.0, 30.0)  # what txengine's --gain and GAIN accept
META_KEYS = {"on_boot", "notice_accepted_at"}

PTY_NAMES = [
    "None", "News", "Current affairs", "Information", "Sport", "Education", "Drama",
    "Culture", "Science", "Varied", "Pop music", "Rock music", "Easy listening",
    "Light classical", "Serious classical", "Other music", "Weather", "Finance",
    "Children's programmes", "Social affairs", "Religion", "Phone-in", "Travel",
    "Leisure", "Jazz music", "Country music", "National music", "Oldies music",
    "Folk music", "Documentary", "Alarm test", "Alarm",
]


def rds_text(value: Any, limit: int) -> str:
    """Plain ASCII for RDS: accents folded (Brașov -> Brasov), controls and
    anything a receiver can't show dropped, at most `limit` characters."""
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii")
    text = re.sub(r"[^\x20-\x7e]", " ", text)
    return re.sub(r"\s+", " ", text).strip()[:limit]


def _num(value: Any, lo: float, hi: float, name: str, integer: bool = False) -> float | int:
    try:
        num = float(value)
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a number") from None
    if not lo <= num <= hi:
        raise ValueError(f"{name} must be between {lo:g} and {hi:g}")
    return int(round(num)) if integer else num


def _bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def validate(raw: dict) -> dict:
    """A complete, checked settings dict. Raises ValueError naming the field."""
    s = dict(DEFAULTS)
    s.update({k: v for k, v in (raw or {}).items() if k in DEFAULTS and v is not None})
    out: dict[str, Any] = {}
    out["on_boot"] = _bool(s["on_boot"])
    out["frequency_mhz"] = round(float(_num(s["frequency_mhz"], 87.5, 108.0, "Frequency")), 2)
    out["power"] = _num(s["power"], 0, 7, "Power", integer=True)
    ppm = str(s["ppm"]).strip().lower()
    if ppm not in ("auto", "off"):
        ppm = f"{float(_num(ppm, -200, 200, 'Crystal correction')):g}"
    out["ppm"] = ppm
    out["deviation"] = _num(s["deviation"], 10000, 75000, "Deviation", integer=True)
    if str(s["preemph"]) not in ("eu", "us", "off"):
        raise ValueError("Pre-emphasis must be eu, us or off")
    out["preemph"] = str(s["preemph"])
    if str(s["stereo"]) not in ("auto", "stereo", "mono"):
        raise ValueError("Stereo must be auto, stereo or mono")
    out["stereo"] = str(s["stereo"])
    out["pilot"] = _num(s["pilot"], 0, 10000, "Pilot", integer=True)
    out["rds"] = _bool(s["rds"])
    out["rds_level"] = _num(s["rds_level"], 1000, 7500, "RDS level", integer=True)
    out["ps"] = rds_text(s["ps"], 8) or "SAFYDO"
    pi = str(s["pi"]).strip().upper()
    if not re.fullmatch(r"[0-9A-F]{4}", pi):
        raise ValueError("PI code must be 4 hex digits")
    out["pi"] = pi
    out["pty"] = _num(s["pty"], 0, 31, "Programme type", integer=True)
    if str(s["rt_mode"]) not in ("now_playing", "fixed", "off"):
        raise ValueError("RadioText must be now_playing, fixed or off")
    out["rt_mode"] = str(s["rt_mode"])
    out["rt"] = rds_text(s["rt"], 64)
    out["gain_db"] = round(float(_num(s["gain_db"], -24, 12, "Gain")), 1)
    out["volume"] = _num(s["volume"], 0, 100, "Input volume", integer=True)
    out["limiter"] = _bool(s["limiter"])
    out["cutoff"] = _num(s["cutoff"], 5000, 15000, "Low-pass", integer=True)
    out["notice_accepted_at"] = str(s["notice_accepted_at"] or "")[:40]
    return out


def volume_db(volume: int) -> float:
    """dB for a 0-100 % volume, mpv's curve (cubic: 50 % = -18 dB), so the FM
    slider feels like the main one. 0 is txengine's floor."""
    if volume <= 0:
        return GAIN_LIMITS[0]
    return 60 * math.log10(volume / 100)


def effective_gain(s: dict) -> float:
    """What txengine is told: the gain trim plus the input volume."""
    total = float(s["gain_db"]) + volume_db(int(s["volume"]))
    return round(max(GAIN_LIMITS[0], min(GAIN_LIMITS[1], total)), 1)


def txengine_args(s: dict) -> list[str]:
    """txengine flags for settings `s` (already validated). The audio input,
    FIFO and control socket are added by fmtx_run.sh."""
    args = [
        "wfm", "tx",
        "-f", f"{s['frequency_mhz']:.2f}",
        "-g", "4",
        f"--power={s['power']}",  # always explicit: txengine's own default is 7 (16 mA)
        f"--ppm={s['ppm']}",
        f"--deviation={s['deviation']}",
        f"--pilot={s['pilot']}",
        f"--rds-level={s['rds_level']}",
        f"--preemph={s['preemph']}",
        f"--stereo={s['stereo']}",
        f"--cutoff={s['cutoff']}",
        f"--gain={effective_gain(s)}",
        f"--rds={1 if s['rds'] else 0}",
        f"--ps={s['ps']}",
        f"--pi={s['pi']}",
        f"--pty={s['pty']}",
        f"--rt={s['rt'] if s['rt_mode'] == 'fixed' else ''}",
    ]
    if not s["limiter"]:
        args.append("--no-limiter")
    return args


STATUS_RE = {
    "seconds": r"status: ([\d.]+) s",
    "rate": r"rate ([\d.]+) S/s",
    "peak_deviation_khz": r"peak deviation ([\d.]+) kHz",
    "mpx_power_dbr": r"MPX power ([+-]?[\d.]+) dBr",
    "limiter_db": r", limiter ([+-]?[\d.]+) dB",
    "hf_limiter_db": r"HF limiter ([+-]?[\d.]+) dB",
    "clipped": r"clipped (\d+)",
    "audio_underruns": r"audio underruns (\d+)",
    "output_underruns": r"output underruns (\d+)",
    "crystal_ppm": r"crystal ([+-][\d.]+) ppm",
}


def parse_status(line: str) -> dict:
    out: dict[str, Any] = {}
    m = re.search(r"audio buffer (\d+)/(\d+)", line)
    if m:
        out["audio_buffer"] = [int(m.group(1)), int(m.group(2))]
    for key, pattern in STATUS_RE.items():
        m = re.search(pattern, line)
        if m:
            val = m.group(1)
            out[key] = int(val) if val.isdigit() else float(val)
    return out


def _gpio4_taken() -> str:
    """Something in config.txt that drives GPIO 4 (1-wire's default pin)."""
    try:
        text = BOOT_CONFIG.read_text(errors="replace")
    except OSError:
        return ""
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip().replace(" ", "")
        if line.startswith("dtoverlay=w1-gpio"):
            m = re.search(r"gpiopin=(\d+)", line)
            if (int(m.group(1)) if m else 4) == 4:  # 4 is 1-wire's default pin
                return "1-wire (w1-gpio) uses GPIO 4"
        if line.startswith("dtoverlay=gpio-shutdown") and re.search(r"gpio_pin=4\b", line):
            return "gpio-shutdown uses GPIO 4"
    return ""


class FmTx:
    def __init__(
        self,
        cfg_get: Callable[[str], Any],
        cfg_set: Callable[[str, Any], None],
        now_playing: Callable[[], str],
        restart_output: Callable[[], None],
    ) -> None:
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        self._now_playing = now_playing
        self._restart_output = restart_output
        self._lock = threading.RLock()
        self._rt_sent = ""
        self._loop: threading.Thread | None = None
        self.error = ""

    # --- settings ------------------------------------------------------------

    def settings(self) -> dict:
        raw = {k: self._cfg_get(f"fmtx.{k}") for k in DEFAULTS}
        try:
            return validate(raw)
        except ValueError:
            # A hand-edited config with a bad value: fall back field by field.
            good = {}
            for k, v in raw.items():
                try:
                    validate({k: v})
                    good[k] = v
                except ValueError:
                    pass
            return validate(good)

    def update(self, changes: dict) -> dict:
        with self._lock:
            current = self.settings()
            new = validate({**current, **changes})
            changed = {k for k in DEFAULTS if new[k] != current[k]}
            for k in changed:
                v = new[k]
                self._cfg_set(f"fmtx.{k}", ("true" if v else "false") if isinstance(v, bool) else str(v))
            if self.on() and changed - LIVE_KEYS - META_KEYS:
                self._restart_tx()
            elif self.on():
                self._apply_live(new, changed)
            return self.state()

    # --- availability --------------------------------------------------------

    @staticmethod
    def installed() -> bool:
        return TXENGINE.is_file() and os.access(TXENGINE, os.X_OK)

    @staticmethod
    def on() -> bool:
        return ON_MARK.exists()

    def unavailable_reason(self) -> str:
        if not self.installed():
            return "The transmitter program (txengine) is not installed. See docs/fm-tx.md"
        taken = _gpio4_taken()
        if taken:
            return f"{taken}. Remove it from config.txt first"
        return ""

    # --- switching -----------------------------------------------------------

    def start(self) -> dict:
        """Caller has checked the GPIO policy and the notice."""
        with self._lock:
            reason = self.unavailable_reason()
            if reason:
                raise RuntimeError(reason)
            self.error = ""
            RUN_DIR.mkdir(parents=True, exist_ok=True)
            self._ensure_fifo()
            ON_MARK.touch()
            if not self._systemctl("start", UNIT) or not self._wait_socket(8.0):
                ON_MARK.unlink(missing_ok=True)
                self._systemctl("stop", UNIT)
                self.error = self._last_journal_error() or "the transmitter did not start"
                raise RuntimeError(self.error)
            self._rt_sent = ""
            self._restart_output()
            self._ensure_loop()
            return self.state()

    def stop(self) -> dict:
        with self._lock:
            was_on = self.on()
            ON_MARK.unlink(missing_ok=True)
            self._systemctl("stop", UNIT)
            if was_on:
                self._restart_output()
            return self.state()

    def boot(self) -> None:
        """At backend start: go on the air only if the user asked for that."""
        if self.on():
            self._ensure_loop()
            return
        if self.settings()["on_boot"] and self.installed():
            try:
                self.start()
            except RuntimeError as exc:
                print(f"fmtx: on-boot start failed: {exc}", flush=True)

    # --- status --------------------------------------------------------------

    def state(self) -> dict:
        on = self.on()
        running = on and self._active()
        meters: dict = {}
        if running:
            try:
                line = STATUS_FILE.read_text(errors="replace").strip()
                if time.time() - STATUS_FILE.stat().st_mtime < 5:
                    meters = parse_status(line)
            except OSError:
                pass
        return {
            "installed": self.installed(),
            "unavailable": self.unavailable_reason(),
            "on": on,
            "running": running,
            "path": self._path() if on else None,
            "meters": meters,
            "error": self.error,
            "settings": self.settings(),
            "pty_names": PTY_NAMES,
        }

    def meters(self) -> dict:
        """Input (what the tap hands over) and output (txengine's own status
        line, 4 Hz) for the FM TX tab. Stale readings come back as None."""
        out: dict[str, Any] = {"input": None, "output": None}
        if not self.on():
            return out
        now = time.time()
        try:
            if now - LEVEL_FILE.stat().st_mtime < 1.0:
                import json  # noqa: PLC0415

                out["input"] = json.loads(LEVEL_FILE.read_text())
        except (OSError, ValueError):
            pass
        try:
            if now - STATUS_FILE.stat().st_mtime < 2.0:
                out["output"] = parse_status(STATUS_FILE.read_text(errors="replace"))
        except OSError:
            pass
        return out

    @staticmethod
    def _path() -> str:
        """Which way the audio reaches the transmitter (mpv_daemon.sh's choice)."""
        try:
            return (RUN_DIR / "fmtx.path").read_text().strip() or "unknown"
        except OSError:
            return "unknown"

    # --- internals -----------------------------------------------------------

    @staticmethod
    def _systemctl(*args: str) -> bool:
        try:
            return subprocess.run(["systemctl", *args], capture_output=True, timeout=30, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return False

    def _active(self) -> bool:
        return self._systemctl("is-active", "--quiet", UNIT)

    @staticmethod
    def _ensure_fifo() -> None:
        import stat

        try:
            st = FIFO.lstat()
            if stat.S_ISFIFO(st.st_mode) and st.st_uid == 0:
                return
            FIFO.unlink()
        except FileNotFoundError:
            pass
        os.mkfifo(FIFO, 0o600)

    @staticmethod
    def _wait_socket(timeout: float) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if CTL_SOCK.exists():
                return True
            time.sleep(0.2)
        return False

    @staticmethod
    def _last_journal_error() -> str:
        try:
            out = subprocess.run(
                ["journalctl", "-u", UNIT, "-n", "20", "--no-pager", "-o", "cat"],
                capture_output=True, text=True, errors="replace", timeout=10, check=False,
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return ""
        for line in reversed(out.splitlines()):
            if "ERROR" in line or "error:" in line:
                return line.strip()[-300:]
        return ""

    def command(self, line: str) -> str:
        """One control command; returns txengine's reply ('OK ...' / 'ERR ...')."""
        line = line.replace("\n", " ").replace("\r", " ")
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(2.0)
            s.connect(str(CTL_SOCK))
            s.sendall((line + "\n").encode("ascii", "replace"))
            buf = b""
            while not buf.endswith(b"\n"):
                chunk = s.recv(4096)
                if not chunk:
                    break
                buf += chunk
        return buf.decode("ascii", "replace").strip()

    def _apply_live(self, s: dict, changed: set[str]) -> None:
        cmds = []
        if changed & {"gain_db", "volume"}:
            cmds.append(f"GAIN {effective_gain(s)}")
        if "rds" in changed:
            cmds.append(f"RDS {1 if s['rds'] else 0}")
        if "rds_level" in changed:
            cmds.append(f"RDSLEVEL {s['rds_level']}")
        if "ps" in changed:
            cmds.append(f"PS {s['ps']}")
        if "pi" in changed:
            cmds.append(f"PI {s['pi']}")
        if "pty" in changed:
            cmds.append(f"PTY {s['pty']}")
        if changed & {"rt_mode", "rt"}:
            self._rt_sent = None  # type: ignore[assignment]  # resend on the next tick
            if s["rt_mode"] == "fixed":
                cmds.append(f"RT {s['rt']}")
        for c in cmds:
            try:
                reply = self.command(c)
                if not reply.startswith("OK"):
                    print(f"fmtx: {c!r} -> {reply}", flush=True)
            except OSError as exc:
                print(f"fmtx: {c!r} failed: {exc}", flush=True)

    def _restart_tx(self) -> None:
        self._systemctl("restart", UNIT)
        self._wait_socket(8.0)
        self._rt_sent = ""

    # --- background: RadioText and the tap's sample rate ---------------------

    def _ensure_loop(self) -> None:
        if self._loop and self._loop.is_alive():
            return
        self._loop = threading.Thread(target=self._run_loop, name="fmtx", daemon=True)
        self._loop.start()

    def _run_loop(self) -> None:
        while self.on():
            try:
                self._tick()
            except Exception as exc:  # noqa: BLE001 — never let the loop die
                print(f"fmtx: tick: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(3)

    def _tick(self) -> None:
        with self._lock:
            # The control socket's presence first: forking systemctl every 3 s
            # just to hear "active" was most of this loop's cost.
            if not self.on() or not (CTL_SOCK.exists() or self._active()):
                return
            # The tap reports the speaker's rate; txengine must read the FIFO at it.
            try:
                tap = RATE_FILE.read_text().split()
                started = STARTED_FILE.read_text().split()
                if tap and tap != started:
                    print(f"fmtx: input is now {tap}, was {started}: restarting the transmitter", flush=True)
                    self._restart_tx()
                    return
            except OSError:
                pass
            s = self.settings()
            if s["rt_mode"] != "now_playing" or not s["rds"]:
                return
            text = rds_text(self._now_playing(), 64) or s["ps"]
            if text != self._rt_sent:
                if self.command(f"RT {text}").startswith("OK"):
                    self._rt_sent = text


def _cli(argv: list[str]) -> int:
    if argv[:1] != ["args"]:
        print("usage: python3 -m backend.services.fmtx args", file=sys.stderr)
        return 2
    # The yaml helper directly, not backend.config, which would import the whole
    # player stack (as stream_settings does). A broken config stops the launch:
    # unlike mpv, the transmitter must not start on settings nobody chose.
    import importlib.util  # noqa: PLC0415

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("yaml_edit", root / "scripts" / "_yaml_edit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tree = mod.load(root / "config" / "player.yaml")
    raw = {k: mod.get_key(tree, f"fmtx.{k}") for k in DEFAULTS}
    try:
        print("\n".join(txengine_args(validate(raw))))
    except ValueError as exc:
        print(f"fmtx settings: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
