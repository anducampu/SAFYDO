"""Watch playback for an output that falls behind, and work out whose fault it is.

Two different faults look the same from here: mpv's clock advances by the audio
the sink consumed, and in both it advances by less than wall time.

1. A speaker that cannot keep up with SBC-XQ. A sink advertises dual channel
   and a bitpool, and nothing in that says whether its radio can actually drain
   the result. The IKEA KALLSUP advertises the same SBC capabilities as the JBL
   Go 3 and plays SBC-XQ ~13 % slower than real time, which is heard as stutter.
   Measured on the 3 A+ (2026-11-13): Go 3 behind in 2 of 234 one-second
   samples, KALLSUP in 67 of 227, and in 0 of 40 once on standard SBC.

2. Our own output stuck in a bad state, on any codec (2026-11-20, JBL Boombox
   3). mpv reported an underrun every 5.7 s, from boot onwards, through a
   bluealsa restart, a codec change and a station change. The host stopped
   sending for ~0.25 s each time (ACL TX fell to 0-20 packets/s from ~105) and
   the speaker played the gap as clicks and garble. No HCI command, process or
   scan lined up with the gaps; the period matches a 0.5 s buffer drained at
   48000/44100 (8.8 %). One mpv `ao-reload` cleared it at once. The trigger was
   not found, and a later cold reconnect did not bring it back. Because it
   looked like case 1, the old probe moved the Boombox to standard SBC, where
   the underruns carried on.

So the response escalates. The first bad window reopens mpv's audio output,
which is cheap (a ~0.2 s gap) and is the cure for case 2. Only if the next
window is still bad, on SBC-XQ, does the speaker get the blame:
bt_codec_select.sh --deny-xq records it and reconnects with bluealsa on
standard SBC (a live switch drops the link on both speakers tested). Later
connections start there, and Retry XQ in the UI clears the record.

If a reload does not cure it, the speaker is reconnected (resets both ends of
the stream). Reloads are limited to one per 10 min and reconnects to one per
30 min, so a fault neither cures cannot turn into a repair every 30 s.

The two faults leave different fingerprints, and the probe now reads them
(2026-11-24). A speaker too slow for SBC-XQ is back-pressure: bluealsa's socket
fills, the plugin's FIFO fills, mpv's write blocks, and its clock lags without
mpv ever running dry. Our own output going wrong is the opposite: mpv reports
"Audio device underrun detected." (it ran dry and restarted the device). On
2026-11-24 the Boombox 3 was moved to standard SBC 2 min after a boot, and mpv
kept underrunning on SBC exactly as on SBC-XQ, on a web stream and on FM:
the codec was never the cause, and the user lost XQ and got a ~10 s silence
for the reconnect. So:
- a window with underruns in UNDERRUN_SECS or more of its seconds never blames
  the speaker; it only gets the reload / reconnect steps;
- if a speaker the probe moved to standard SBC still falls behind there with
  underruns, the record is lifted again (no reconnect; its next connection
  starts on SBC-XQ);
- an output that is stuck (as after a controller recovery: 30 of 30) reloads
  after FAST_S seconds instead of a full window.

What "behind" means changed the same day. mpv's device buffer is now 0.5 s
(stream_settings.alsa_buffer, it was 100 ms and ran dry after every short
Bluetooth stall), so a stall is absorbed: mpv's clock pauses for a moment and
then catches up. Counting seconds below 0.95 read those stalls as faults (3 of
30) and reconnected a healthy speaker. A window is now judged by its overall
pace, the clock's advance over the wall time of all 30 s: absorbed stalls read
~1.00 (measured), a speaker that cannot keep up stays below (KALLSUP ~0.87),
and a stuck output is near 0.
A third cause looks the same as the first: a crowded 2.4 GHz band (2026-11-29,
Boombox 3, Riviera Radio and FM). Neighbouring WiFi takes the air, the
controller drops the busy channels (33 of 79 left, 2431-2472 MHz gone: the own AP, channel 9), every
packet waits for a free slot, and the link drains slower than real time: pace
0.80-0.89, no underruns, the same back-pressure as a slow speaker. The soak log
shows the sags minute for minute with the channel count. Nothing on our side
cures that: a reload only adds a gap, a reconnect adds a ~10 s silence (both
were heard as cuts), and moving the speaker off SBC-XQ would cost quality for
an outside cause. So a slow window without underruns while fewer than
CROWDED_CHANNELS channels are left is logged as congestion and left alone; it
never counts against the speaker or SBC-XQ. Underruns (our fault) still get the
reload / reconnect steps whatever the air is like.

The underrun count comes from a second IPC connection that asks mpv for its
warnings (`request_log_messages warn`); the shared command connection has all
events off and stays that way.
"""

from __future__ import annotations

import json
import socket
import subprocess
import threading
import time
from collections import deque
from pathlib import Path

from backend.config import INSTALL_DIR
from backend.services.bluetooth import AFH_TOTAL, afh_channels, reconnecting, switched_off

BT_STATUS_FILE = Path("/var/lib/audio-player/bt_status.json")

SKIP_S = 8.0  # stream start-up: mpv waits for cache, a stutter here is not the sink
WINDOW = 30  # usable one-second samples per verdict
# Overall pace (clock advance / wall time over the window) below which playback
# is falling behind. Healthy with stalls absorbed: 0.996-1.004 (2026-11-24);
# KALLSUP on SBC-XQ ~0.87 (13 % slow).
MIN_PACE = 0.95
MIN_CACHE_S = 2.0  # a network stream this low on cache may be starving, not the sink
RELOAD_COOLDOWN_S = 600.0  # at most one output reload per connection per 10 min
# When a reload did not cure it, reconnect the speaker: that resets both ends of
# the stream, and is what brought the Boombox back on 2026-11-20. Rarer still,
# because it is a ~10 s gap.
RECONNECT_COOLDOWN_S = 1800.0
# Seconds of a window in which mpv ran dry. At or above this the fault is ours
# (the host side), not the speaker's, and SBC-XQ is never denied for it. The
# 2026-11-24 Boombox windows had underruns in 4-6 of the 30 seconds.
UNDERRUN_SECS = 2
# An output this far behind over the last FAST_S seconds is stuck, not
# stuttering (after a controller recovery it read 30 of 30): reload without
# waiting for the rest of the window. Longer than any absorbed stall.
FAST_S = 8
FAST_PACE = 0.5
# Fewer AFH channels than this = the band is crowded (quiet air: 75-79; one
# 20 MHz WiFi network beside the box: ~54, which is normal and still judged; the
# 2026-11-29 evening: 20-45). A slow window without underruns is then the air,
# not the speaker or our output.
CROWDED_CHANNELS = 45
CROWDED_LOG_S = 300.0  # say "crowded" at most every 5 min


def _pace(samples) -> float:
    """mpv's clock advance over wall time across these samples (1.0 = real time)."""
    wall = sum(w for _, w, _ in samples)
    return sum(d for d, _, _ in samples) / wall if wall > 0 else 1.0


class UnderrunListener:
    """Count mpv's "Audio device underrun detected." warnings.

    A dedicated IPC connection with log messages on (warn and above, which is
    a handful of lines an hour on a healthy box). Reconnects by itself when
    mpv restarts; `count` only ever grows.
    """

    def __init__(self, socket_path) -> None:
        self.socket_path = str(socket_path)
        self.count = 0
        self.connected = False

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="xq-underruns").start()

    def _run(self) -> None:
        while True:
            try:
                self._listen()
            except (OSError, ValueError):
                pass
            self.connected = False
            time.sleep(2.0)

    def _listen(self) -> None:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(5.0)
            sock.connect(self.socket_path)
            sock.sendall(b'{"command":["request_log_messages","warn"]}\n')
            sock.settimeout(None)  # block: a quiet mpv sends nothing for hours
            self.connected = True
            buf = b""
            while True:
                chunk = sock.recv(65536)
                if not chunk:
                    return  # mpv went away
                buf += chunk
                *lines, buf = buf.split(b"\n")
                for line in lines:
                    if b"underrun" not in line:
                        continue
                    try:
                        msg = json.loads(line.decode("utf-8", "replace"))
                    except ValueError:
                        continue
                    if msg.get("event") == "log-message" and "underrun" in str(msg.get("text", "")).lower():
                        self.count += 1


class XqProbe:
    def __init__(self, mpv, on_reconnected=None, controller_ok=None) -> None:
        self.mpv = mpv
        self.underruns = UnderrunListener(mpv.socket_path)
        self._underruns_seen = 0  # listener count at the previous sample
        # A dead controller looks just like a speaker falling behind.
        self.controller_ok = controller_ok
        # The verdict reconnects the speaker (bluealsa restarts in the other
        # mode), so playback stops; this brings it back.
        self.on_reconnected = on_reconnected
        self._key: tuple | None = None  # (mac, codec) of the connection being watched
        self._xq_judged = False  # SBC-XQ verdict given for this connection
        self._reloaded_at: float | None = None  # monotonic, last ao-reload for this connection
        self._reconnected_at: float | None = None  # monotonic, last reconnect by the probe
        self._reload_failed_logged = False
        self._healthy_logged = False
        self._xq_lifted: set[str] = set()  # lifted once per backend run, never flip-flop
        self._playing_since: float | None = None
        self._last: tuple[float, float] | None = None
        # (clock advance, wall time, ran dry) per usable second
        self._samples: deque[tuple[float, float, bool]] = deque(maxlen=WINDOW)
        self.last_verdict: dict | None = None
        self._crowded_logged_at: float | None = None

    def start(self) -> None:
        self.underruns.start()
        threading.Thread(target=self._run, daemon=True, name="xq-probe").start()

    def _run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — never let the probe die
                print(f"xq-probe: {type(exc).__name__}: {exc}", flush=True)
            time.sleep(1.0 if self._watching() else 5.0)

    def _watching(self) -> bool:
        return self._key is not None and self._playing_since is not None

    def _bt(self) -> dict:
        try:
            return json.loads(BT_STATUS_FILE.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def _reset_samples(self) -> None:
        self._underruns_seen = self.underruns.count
        self._playing_since = None
        self._last = None
        self._samples.clear()

    def tick(self) -> None:
        if switched_off():
            if self._key is not None:
                self._key = None
                self._reset_samples()
            return
        bt = self._bt()
        mac, codec = bt.get("device_mac") or bt.get("mac"), bt.get("codec")
        key = (mac, codec) if bt.get("connected") else None
        if key != self._key:
            # New connection or new codec: judge afresh.
            self._key = key
            self._xq_judged = codec != "SBC-XQ"
            self._reloaded_at = None
            self._reload_failed_logged = False
            self._healthy_logged = False
            self._reset_samples()
        if key is None or not self.mpv.available():
            return

        now = time.monotonic()
        idle = self.mpv.get_property_safe("core-idle", True)
        paused = self.mpv.get_property_safe("pause", False)
        pos = self.mpv.get_property_safe("time-pos")
        if idle or paused or pos is None:
            self._reset_samples()
            return
        if self._playing_since is None:
            self._playing_since = now
        if now - self._playing_since < SKIP_S:
            self._last = (now, pos)
            self._underruns_seen = self.underruns.count  # start-up underruns prove nothing
            return

        path = str(self.mpv.get_property_safe("path", "") or "")
        # ytdl:// too: a web link's path is its playlist entry, not the URL.
        if path.startswith(("http://", "https://", "ytdl://")):
            cache = self.mpv.get_property_safe("demuxer-cache-duration", 0) or 0
            if cache < MIN_CACHE_S:
                self._last = None  # the gap across a starved spell proves nothing
                self._underruns_seen = self.underruns.count
                return

        underruns = self.underruns.count
        dry = underruns != self._underruns_seen
        self._underruns_seen = underruns
        if self._last is not None:
            wall = now - self._last[0]
            # A late tick or a seek makes the ratio meaningless; skip it.
            if 0.7 <= wall <= 1.6 and pos >= self._last[1]:
                self._samples.append((pos - self._last[1], wall, dry))
        self._last = (now, pos)

        if len(self._samples) < WINDOW:
            if len(self._samples) >= FAST_S and _pace(list(self._samples)[-FAST_S:]) < FAST_PACE:
                self._fast_reload(mac, codec, now)
            return
        self._judge(mac, codec, now)

    def _can_reload(self, now: float) -> bool:
        return self._reloaded_at is None or now - self._reloaded_at >= RELOAD_COOLDOWN_S

    def _reload(self, mac: str, codec: str, now: float, why: str) -> None:
        print(f"xq-probe: {mac} ({codec}) {why} — reloading mpv's audio output", flush=True)
        self._reloaded_at = now
        self._reload_failed_logged = False
        self._healthy_logged = False
        try:
            self.mpv.command("ao-reload")
        except Exception as exc:  # noqa: BLE001 — mpv gone or busy: the next window retries
            print(f"xq-probe: ao-reload failed: {type(exc).__name__}: {exc}", flush=True)
        # The reload itself stalls the clock for a moment; judge from scratch.
        self._reset_samples()

    def _fast_reload(self, mac: str, codec: str, now: float) -> None:
        if not self._can_reload(now):
            return  # the full window decides what comes next
        if self.controller_ok is not None and not self.controller_ok():
            self._reset_samples()  # the guard's job, not ours
            return
        recent = list(self._samples)[-FAST_S:]
        if not any(d for *_, d in recent) and self._crowded(mac, now, f"pace {_pace(recent):.3f} over {FAST_S} s"):
            self._samples.clear()
            return
        self._reload(mac, codec, now, f"output stuck (pace below {FAST_PACE} for {FAST_S} s)")

    def _crowded(self, mac: str, now: float, what: str) -> bool:
        """True (and logged now and then) when the band is too busy to judge."""
        channels = afh_channels(mac)
        if channels is None or channels >= CROWDED_CHANNELS:
            return False
        if self.last_verdict is not None:
            self.last_verdict["channels"] = channels
            self.last_verdict["crowded"] = True
        if self._crowded_logged_at is None or now - self._crowded_logged_at >= CROWDED_LOG_S:
            self._crowded_logged_at = now
            print(
                f"xq-probe: {mac} behind ({what}) but the 2.4 GHz band is crowded"
                f" ({channels} of {AFH_TOTAL} channels left) — not the speaker or our output; leaving it alone",
                flush=True,
            )
        return True

    def _lift_xq_deny(self, mac: str, pace: float, dry: int, of: int) -> None:
        """The speaker was moved to standard SBC, and it still falls behind there
        with mpv running dry: SBC-XQ was not the cause. Lift the record without
        reconnecting; the next connection starts on SBC-XQ again."""
        self._xq_lifted.add(mac)
        print(
            f"xq-probe: {mac} still runs dry on standard SBC (pace {pace:.3f}, ran dry in {dry} of {of} s)"
            " — SBC-XQ was not the cause; lifting the record (next connection uses SBC-XQ)",
            flush=True,
        )
        subprocess.run(
            [str(INSTALL_DIR / "scripts" / "bt_codec_select.sh"), "--allow-xq", mac],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )

    def _judge(self, mac: str, codec: str, now: float) -> None:
        pace = _pace(self._samples)
        dry = sum(1 for *_, d in self._samples if d)
        of = len(self._samples)
        # Without the listener there is no underrun evidence either way; then
        # the old rule (blame XQ after a failed reload) still applies.
        ours = self.underruns.connected and dry >= UNDERRUN_SECS
        slow = pace < MIN_PACE
        what = f"pace {pace:.3f}, ran dry in {dry} of {of} s"
        self.last_verdict = {
            "mac": mac, "codec": codec, "pace": round(pace, 4), "dry": dry, "of": of, "at": time.time(),
        }

        if not slow and not ours:
            if not self._xq_judged:
                self._xq_judged = True
                print(f"xq-probe: {mac} keeps up with SBC-XQ ({what})", flush=True)
            if self._reloaded_at is not None and not self._healthy_logged:
                # Said once, so the log shows the reload worked.
                self._healthy_logged = True
                print(f"xq-probe: {mac} output healthy again after the reload ({what})", flush=True)
            # Slide: judge the next 30 s on their own.
            self._samples.clear()
            return

        if self.controller_ok is not None and not self.controller_ok():
            print(f"xq-probe: not judging {mac}: the Bluetooth controller is not answering", flush=True)
            self._reset_samples()
            return

        if not ours and self._crowded(mac, now, what):
            # The air, not the speaker: no reload, no reconnect, no XQ verdict.
            self._samples.clear()
            return

        if codec == "SBC" and ours and mac not in self._xq_lifted and self._bt().get("xq_denied"):
            self._lift_xq_deny(mac, pace, dry, of)

        if self._can_reload(now):
            self._reload(mac, codec, now, f"output falling behind ({what})")
            return

        if codec == "SBC-XQ" and not self._xq_judged and slow:
            self._xq_judged = True
            if ours:
                # Underruns are the host running dry: a codec change does not
                # cure that (2026-11-24: it carried on on standard SBC).
                print(f"xq-probe: {mac} slow on SBC-XQ but mpv ran dry ({what}) — our output, keeping SBC-XQ", flush=True)
            else:
                self._reconnected_at = now  # --deny-xq reconnects the speaker itself
                print(
                    f"xq-probe: {mac} cannot keep pace with SBC-XQ ({what}) even after an output reload"
                    " — moving it to standard SBC",
                    flush=True,
                )
                subprocess.run(
                    [str(INSTALL_DIR / "scripts" / "bt_codec_select.sh"), "--deny-xq", mac],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=120,
                    check=False,
                )
                if self.on_reconnected is not None:
                    self.on_reconnected()
                return

        # The key survives a reconnect (same speaker, same codec), so this
        # cooldown holds across it.
        if self._reconnected_at is None or now - self._reconnected_at >= RECONNECT_COOLDOWN_S:
            self._reconnected_at = now
            print(
                f"xq-probe: {mac} ({codec}) still falling behind ({what}) after an output reload"
                " — reconnecting the speaker",
                flush=True,
            )
            self._reconnect(mac)
            self._reset_samples()
            return

        if not self._reload_failed_logged:
            self._reload_failed_logged = True
            print(
                f"xq-probe: {mac} ({codec}) still falling behind ({what}) after a reload and a reconnect;"
                " leaving it alone for now",
                flush=True,
            )
        # Keep sliding; don't repeat the verdict every second.
        self._samples.clear()

    def _reconnect(self, mac: str) -> None:
        try:
            with reconnecting():
                subprocess.run(
                    ["bluetoothctl", "disconnect", mac],
                    capture_output=True, text=True, errors="replace", timeout=20, check=False,
                )
                time.sleep(3)
                subprocess.run(
                    [str(INSTALL_DIR / "scripts" / "bt_connect.sh"), mac],
                    capture_output=True,
                    text=True,
                    errors="replace",
                    timeout=120,
                    check=False,
                )
        except (OSError, subprocess.SubprocessError) as exc:
            print(f"xq-probe: reconnect failed: {type(exc).__name__}: {exc}", flush=True)
        if self.on_reconnected is not None:
            self.on_reconnected()
