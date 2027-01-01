"""Which of Safydo's features use the processor and the memory right now.

Measured over a second or two when somebody asks, never in the background: every
process by its CPU time and its own memory, and the backend's threads by name,
because the LED meters, the LCD plate and others run inside it. What the player
(mpv) does for several features at once can't be split, so its row says what is
switched on.
"""

from __future__ import annotations

import os
import re
import threading
import time
from pathlib import Path

HZ = os.sysconf("SC_CLK_TCK")

# (id, what a user calls it, the settings tab that switches it, how to use less)
FEATURES = {
    "player": ("Player", None, ""),
    "outputs": ("Several outputs at once", "hardware", "Switch off the outputs you don't listen to."),
    "bluetooth": ("Bluetooth sound", "bluetooth", "A simpler codec, such as SBC, needs less than LDAC or aptX HD."),
    "hdmi": ("HDMI screen", "hardware", "Switch off the picture on the HDMI screen."),
    "fmtx": ("FM transmitter", "hardware", "Switch off the FM transmitter."),
    "fm": ("FM radio", None, "Stop the FM radio when you don't listen to it."),
    "codec": ("Codec Zero", "hardware", "Stop the live input when you don't need it."),
    "restream": ("Streaming out", "restream", "Auto sends the original on and needs almost nothing; of the encoders MP3 needs the least."),
    "recording": ("Recording", "recording", "MP3 needs less than Opus; Original needs almost nothing."),
    "links": ("Web links", "general", "Looking a link up is heavy, but short."),
    "loudness": ("Equal loudness measuring", "streams", "It ends by itself once every station is measured."),
    "blinkt": ("Blinkt LED meter", "hardware", "Switch off the Blinkt."),
    "matrix": ("5x5 LED matrix", "hardware", "Pick another layout than the five bands, or switch it off."),
    "lcd": ("LCD plate", "hardware", "Switch off the LCD plate."),
    "inky": ("E-paper screen", "hardware", "It only works while the picture changes."),
    "stations": ("Station check, logos and sync", "sources", "Checks and logo searches end by themselves."),
    "cast": ("AirPlay and Spotify", "general", "Switch off the one you don't use."),
    "mqtt": ("MQTT", "mqtt", "A longer status interval means less work."),
    "update": ("Software update", None, "It ends by itself."),
    "web": ("Safydo and its web page", None, "Every open page costs some: close the ones you don't look at."),
    "system": ("The system", None, ""),
}
# The backend's threads, by the start of their name.
THREADS = (
    ("blinkt", "blinkt"), ("matrix", "matrix"), ("lcd-", "lcd"), ("inky", "inky"), ("loudness", "loudness"), ("mqtt", "mqtt"),
    ("station-sync", "stations"), ("logo-batch", "stations"), ("stream-check", "stations"), ("stream-info", "stations"),
    ("radio", "fm"), ("fmtx", "fmtx"), ("codec-", "codec"), ("hdmi", "hdmi"), ("schedule", "recording"), ("recorder", "recording"),
    ("update", "update"), ("restream", "restream"), ("song-history", "web"), ("cast-", "cast"),
)


def feature_of(cmd: str, unit: str) -> str:
    """The feature a process belongs to, by its command line and systemd unit."""
    program = os.path.basename(cmd.split(" ", 1)[0])
    if "audio-player-restream" in unit or "audio-player-icecast" in unit:
        return "restream"
    if program in ("ffmpeg", "ffprobe", "nice"):
        if "ebur128" in cmd or "loudnorm" in cmd:
            return "loudness"
        return "recording" if ".part" in cmd or "record" in cmd else "stations"
    if program == "mpv":  # before yt-dlp: mpv's options name it
        return "player"
    if "yt-dlp" in cmd:
        return "links"
    if program in ("shairport-sync", "librespot"):
        return "cast"
    if "codec_tap.py" in cmd:
        return "outputs"
    if "hdmi_screen.py" in cmd:
        return "hdmi"
    if "inky_panel" in cmd:
        return "inky"
    if "codec_meter.py" in cmd or "codec-capture" in unit:
        return "codec"
    if "audio-player-fmtx" in unit:
        return "fmtx"
    if "audio-player-radio" in unit or "audio-player-si4705" in unit:
        return "fm"
    if "audio-player-update" in unit or program in ("apt", "apt-get", "dpkg"):
        return "update"
    if "audio-player-mpv" in unit:
        return "player"
    if program.startswith("bluealsa") or program == "bluetoothd" or "audio-player-bt" in unit:
        return "bluetooth"
    if program == "nginx" or "audio-player-backend" in unit:
        return "web"
    return "system"


def _ticks(stat: str) -> int:
    """utime + stime. The name before them may hold spaces and brackets."""
    fields = stat.rsplit(")", 1)[1].split()
    return int(fields[11]) + int(fields[12])


def _processes(proc: Path) -> dict[int, int]:
    out = {}
    for p in proc.iterdir():
        if p.name.isdigit():
            try:
                out[int(p.name)] = _ticks((p / "stat").read_text(errors="replace"))
            except (OSError, ValueError, IndexError):
                continue  # ended meanwhile
    return out


def _own_threads(proc: Path) -> dict[str, int]:
    out: dict[str, int] = {}
    for t in threading.enumerate():
        which = next((f for start, f in THREADS if t.name.startswith(start)), None)
        if which and t.native_id:
            try:
                out[which] = out.get(which, 0) + _ticks((proc / "self/task" / str(t.native_id) / "stat").read_text(errors="replace"))
            except (OSError, ValueError, IndexError):
                continue
    return out


def _memory(status: str) -> int:
    """What would be free without it: not the libraries it shares with others.
    Swap is compressed memory here, about a third of its size."""
    kb = {k: int(v) for k, v in re.findall(r"^(RssAnon|VmSwap):\s+(\d+) kB", status, re.M)}
    return (kb.get("RssAnon", 0) + kb.get("VmSwap", 0) // 3) * 1024


def measure(seconds: float = 1.5, extras: list[str] | None = None, proc: Path = Path("/proc")) -> list[dict]:
    """[{id, name, cpu: % of the whole board, memory: bytes, tab, hint}], the
    busiest first. `extras`: what is switched on in the player."""
    before, own = _processes(proc), _own_threads(proc)
    began = time.monotonic()
    time.sleep(seconds)
    after, own_after = _processes(proc), _own_threads(proc)
    total = max(0.1, time.monotonic() - began) * HZ * (os.cpu_count() or 1)
    ticks: dict[str, int] = {}
    memory: dict[str, int] = {}
    for pid, now in after.items():
        d = proc / str(pid)
        try:
            cmd = (d / "cmdline").read_bytes().replace(b"\0", b" ").decode("utf-8", "replace").strip()
            unit = (d / "cgroup").read_text(errors="replace")
            held = _memory((d / "status").read_text(errors="replace")) if cmd else 0
        except OSError:
            continue
        which = feature_of(cmd, unit) if cmd else "system"
        ticks[which] = ticks.get(which, 0) + max(0, now - before.get(pid, now))
        memory[which] = memory.get(which, 0) + held
    for which, now in own_after.items():  # counted in the backend's process already
        spent = max(0, now - own.get(which, now))
        ticks[which] = ticks.get(which, 0) + spent
        ticks["web"] = max(0, ticks.get("web", 0) - spent)
    out = []
    for which, spent in ticks.items():
        name, tab, hint = FEATURES[which]
        if which == "player" and extras:
            hint = "Working on: " + ", ".join(extras) + "."
        out.append({"id": which, "name": name, "cpu": round(100.0 * spent / total, 1), "memory": memory.get(which, 0),
                    "tab": tab, "hint": hint})
    out = [r for r in out if r["cpu"] >= 0.3 or r["memory"] >= 8 * 1024 * 1024]
    return sorted(out, key=lambda r: (-r["cpu"], -r["memory"]))
