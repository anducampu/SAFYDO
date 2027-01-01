"""Every output at once, each with its own level and balance (docs/codec-zero.md,
docs/usb-audio.md).

The outputs: the Bluetooth speaker, the Codec Zero's stereo line out and mono
speaker, a USB sound card and an HDMI screen. With a speaker connected and a wired output on,
all of them play (outputs.together): mpv plays to the speaker through ALSA's
safydo_multi tap, and scripts/codec_tap.py plays the copy to the wired cards,
late by outputs.wired_delay_ms so they stay in step. Without a speaker, the
wired cards alone; without a wired output, the speaker alone. wired.py has the
rules, shared with mpv_daemon.sh.

Levels: the main volume is mpv's own while a wired output is on, so it moves
everything. Not while the FM transmitter is on: mpv stays at 100 % so the
transmitter's copy keeps its own level, and the main volume goes onto each
output's own level instead (main_volume.py, apply_main()). Each output then has its own: the speaker's own volume (AVRCP, as
the main volume uses when it plays alone), the codec's line out and speaker
gains. Balance: the speaker's through bluealsa's per-channel software volume
(the speaker's own volume stays one figure for both), the line out's on the
codec's left/right gains. The mono speaker has no balance; it plays the L+R mix,
or one side (only while the line out is off: codec_zero.speaker_channel_effective).

The route is checked every few seconds (check()): a speaker that comes or goes
while a wired output is on moves mpv to the matching device and carries on with
what was playing.
"""

from __future__ import annotations

import json
import math
import threading
import time
from pathlib import Path
from typing import Any, Callable

from backend.services import dbus_bluez, main_volume, wired
from backend.services.bluez import device_connected, device_prop
from backend.services.mpv import MpvError
from backend.services.volume_hw import read_hw_volume, set_hw_volume, speaker_has_remote_volume

RUN = Path("/run/audio-player")
TARGET_FILE = RUN / "codec_tap.target"
HDMI_TARGET_FILE = RUN / "codec_tap.hdmi_target"
TAP_STATUS = RUN / "codec_tap.json"
BLUEALSA = "org.bluealsa"
PCM_IFACE = "org.bluealsa.PCM1"

DEFAULTS: dict[str, Any] = {
    "together": True,
    "wired_delay_ms": 0,
    "hdmi_delay_ms": 0,
    "bt_delay_ms": 0,
    "bt_pan": 0,
    "wired_volume": 60,
}
# Wired: 0 = as soon as the relay can (its floor, ~170 ms after the copy
# arrives). Bluetooth: the speaker held back on a delay line, for a speaker
# that is faster than that floor (51-safydo-multi.conf). HDMI: like wired, but
# a delay of its own, since a screen takes its time with the sound.
DELAY_RANGE = (0, 2000)
BT_DELAY_RANGE = (0, 500)
CHECK_EVERY = 1.0
# A speaker that went: move at once (mpv's output is dead). One that came: only
# once its PCM has been there this long. A speaker that has just connected is
# still being set up (codec choice, volume, a speaker-side connect racing ours):
# joined in its first seconds (4 s after it appeared), it stayed out of step
# with the wired side until the stream was restarted (2026-12-11). The wired
# side plays on meanwhile.
JOIN_SETTLE_S = 8.0
RESUME_WINDOW_S = 20.0
# Still resumed when the card comes back within this long after it was pulled out
# while playing (with no speaker to go to, the player waits without an output).
RETURN_WINDOW_S = 600.0
# The level is set once more this long after a card appears: the system restores
# its own idea of the mixer right after the plug.
MIXER_SETTLE_S = 3.0
USB_KEYS = {"usb_db": "level_db", "usb_pan": "pan"}
CODEC_KEYS = ("line_out_db", "speaker_db", "line_out_pan", "speaker_channel", "speaker_channel_line_out")


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


MULTI_LADSPA = Path("/usr/lib/ladspa/cmt.so")  # the speaker's delay line (install.sh: cmt)


def _together(cfg_get: Callable) -> bool:
    value = cfg_get("outputs.together")
    return True if value is None or value == "" else _flag(value)


def together_possible() -> bool:
    return MULTI_LADSPA.is_file()


def bt_pcm_path(mac: str) -> str:
    return f"/org/bluealsa/hci0/dev_{mac.upper().replace(':', '_')}/a2dpsrc/sink"


def bt_pan_levels(pan: int) -> tuple[int, int]:
    """bluealsa's per-channel volume (0-127) for a balance of -100..100.

    bluealsa reads a level v as 10 * log2(v / 127) dB (audio.c), so an amplitude
    g is 127 * 2 ** (20 log10(g) / 10). The near side stays at 127 (0 dB)."""
    from backend.services.codec_zero import pan_gains  # noqa: PLC0415

    def level(g: float) -> int:
        if g <= 0:
            return 0
        return max(1, min(127, round(127 * 2 ** (20 * math.log10(g) / 10))))

    gl, gr = pan_gains(pan)
    return level(gl), level(gr)


FULL_VOLUME = 0x7F7F  # both sides open: how a new transport starts


def bt_levels(pan: int, main_db: float | None = 0.0) -> tuple[int, int]:
    """bt_pan_levels with the main volume added (while the FM transmitter is
    on and the speaker's own volume is not the main one); None = silent."""
    if main_db is None:
        return 0, 0
    if not main_db:
        return bt_pan_levels(pan)
    from backend.services.codec_zero import pan_gains  # noqa: PLC0415

    def level(g: float) -> int:
        if g <= 0:
            return 0
        return max(1, min(127, round(127 * 2 ** ((20 * math.log10(g) + main_db) / 10))))

    gl, gr = pan_gains(pan)
    return level(gl), level(gr)


def pack_volume(left: int, right: int) -> int:
    """org.bluealsa.PCM1 Volume: left in the high byte, right in the low one,
    bit 7 of each = muted."""

    def ch(v: int) -> int:
        return 0x80 if v <= 0 else min(127, v)

    return (ch(left) << 8) | ch(right)


def bt_delay_arg(cfg_get: Callable) -> str:
    """BTDELAY for safydo_multi, in seconds, written the way mpv_daemon.sh
    writes it (multi_mpv_audio_device), so the two device names compare equal."""
    try:
        ms = int(round(float(cfg_get("outputs.bt_delay_ms") or 0)))
    except (TypeError, ValueError):
        ms = 0
    ms = max(BT_DELAY_RANGE[0], min(BT_DELAY_RANGE[1], ms))
    return f"{ms / 1000:.3f}"


def bt_pcm_ready(mac: str) -> bool:
    """bluealsa has the speaker's A2DP PCM: Connected alone is not A2DP up."""
    if not dbus_bluez.available():
        return True  # cannot tell: trust Connected
    try:
        dbus_bluez.get_property(bt_pcm_path(mac), PCM_IFACE, "Volume", bus_name=BLUEALSA)
        return True
    except Exception:  # noqa: BLE001
        return False


def wanted_device(cfg_get: Callable) -> str | None:
    """The mpv audio device mpv_daemon.sh would pick while a wired output is on
    (None when none is: the Bluetooth paths are not ours to judge)."""
    from backend.services.bluetooth import switched_off  # noqa: PLC0415

    names = wired.sinks(cfg_get)
    if not names:
        return None
    mac = str(cfg_get("bluetooth.primary_mac") or "").strip().upper()
    if _together(cfg_get) and together_possible() and not switched_off() and mac and device_connected(mac) and bt_pcm_ready(mac):
        return f"alsa/safydo_multi:DEV={mac},BTDELAY={bt_delay_arg(cfg_get)}"
    return wired.wired_device(names, cfg_get)


def device_matches(actual: str, wanted: str) -> bool:
    return actual.upper() == wanted.upper()


class Outputs:
    def __init__(
        self,
        player,
        codec,
        usb,
        hdmi,
        cfg_get: Callable,
        cfg_set: Callable,
    ) -> None:
        self.player = player
        self.mpv = player.mpv
        self.codec = codec
        self.usb = usb
        self.hdmi = hdmi
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        self._lock = threading.RLock()
        self._sinks: list[str] | None = None  # the wired cards at the last check
        self._mixer_at = 0.0  # set a new card's level again at this time
        self._null_retry_at = 0.0
        self._return_until = 0.0  # resume if an output comes back before this
        self._join_since: float | None = None  # the speaker's PCM seen since
        self._testing = False
        self._last_playing = 0.0
        self._bt_pan_applied: tuple[str, int] | None = None  # (pcm path, packed)
        self._main_sig: tuple | None = None  # what apply_main() last applied
        self._softvol_pending = False
        self.last_error = ""
        self._thread: threading.Thread | None = None

    # --- settings ------------------------------------------------------------

    def settings(self) -> dict:
        out = dict(DEFAULTS)
        out["together"] = _together(self._cfg_get)
        for key in ("wired_delay_ms", "hdmi_delay_ms", "bt_delay_ms", "bt_pan", "wired_volume"):
            value = self._cfg_get(f"outputs.{key}")
            try:
                out[key] = int(round(float(value)))
            except (TypeError, ValueError):
                pass
        for key in ("wired_delay_ms", "hdmi_delay_ms"):
            out[key] = max(DELAY_RANGE[0], min(DELAY_RANGE[1], out[key]))
        out["bt_delay_ms"] = max(BT_DELAY_RANGE[0], min(BT_DELAY_RANGE[1], out["bt_delay_ms"]))
        out["bt_pan"] = max(-100, min(100, out["bt_pan"]))
        out["wired_volume"] = max(0, min(100, out["wired_volume"]))
        return out

    @staticmethod
    def validate(changes: dict) -> dict:
        out: dict[str, Any] = {}
        for key, value in changes.items():
            if key == "together":
                if not isinstance(value, bool):
                    raise ValueError("together must be true or false")
                out[key] = value
            elif key in ("wired_delay_ms", "hdmi_delay_ms", "bt_delay_ms", "bt_pan", "bt_volume"):
                try:
                    n = int(round(float(value)))
                except (TypeError, ValueError):
                    raise ValueError(f"{key} must be a number") from None
                lo, hi = {
                    "wired_delay_ms": DELAY_RANGE,
                    "hdmi_delay_ms": DELAY_RANGE,
                    "bt_delay_ms": BT_DELAY_RANGE,
                    "bt_pan": (-100, 100),
                    "bt_volume": (0, 100),
                }[key]
                if not lo <= n <= hi:
                    raise ValueError(f"{key} must be {lo} to {hi}")
                out[key] = n
            elif key in CODEC_KEYS:
                out[key] = value  # codec_zero.validate judges these
            elif key in USB_KEYS:
                out[key] = value  # usb_audio.py judges these
            elif key == "hdmi_db":
                out[key] = value  # hdmi.py judges it
            else:
                raise ValueError(f"unknown setting {key}")
        return out

    def update(self, changes: dict) -> dict:
        clean = self.validate(changes)
        codec_changes = {k: clean.pop(k) for k in CODEC_KEYS if k in clean}
        usb_changes = {USB_KEYS[k]: clean.pop(k) for k in USB_KEYS if k in clean}
        bt_volume = clean.pop("bt_volume", None)
        hdmi_db = clean.pop("hdmi_db", None)
        with self._lock:
            if codec_changes:
                self.codec.update(codec_changes)
            if usb_changes:
                self.usb.update(usb_changes)
            if hdmi_db is not None:
                self.hdmi.update({"level_db": hdmi_db})
            before = self.settings()
            for key, value in clean.items():
                self._cfg_set(f"outputs.{key}", ("true" if value else "false") if isinstance(value, bool) else str(value))
            after = self.settings()
            if any(after[k] != before[k] for k in ("wired_delay_ms", "hdmi_delay_ms")):
                self.write_target()
            if after["bt_pan"] != before["bt_pan"]:
                self._bt_pan_applied = None
                self.apply_bt_pan()
            if bt_volume is not None:
                mac = self._mac()
                if not mac or not set_hw_volume(mac, bt_volume):
                    self.last_error = "the speaker did not take the volume"
                else:
                    self.player.note_speaker_level(mac, bt_volume)
            if after["together"] != before["together"] or after["bt_delay_ms"] != before["bt_delay_ms"]:
                self.check(force=True)  # move now (a new delay is a new device name)
        return self.state()

    def write_target(self) -> None:
        try:
            RUN.mkdir(parents=True, exist_ok=True)
            s = self.settings()
            for path, key in ((TARGET_FILE, "wired_delay_ms"), (HDMI_TARGET_FILE, "hdmi_delay_ms")):
                tmp = path.with_suffix(".tmp")
                tmp.write_text(f"{s[key]}\n")
                tmp.replace(path)
        except OSError as exc:
            self.last_error = f"delay: {exc}"

    # --- Bluetooth balance -----------------------------------------------------

    def _mac(self) -> str:
        return str(self._cfg_get("bluetooth.primary_mac") or "").strip().upper()

    def apply_bt_pan(self) -> None:
        """Put the balance on the speaker's bluealsa PCM. A new transport (every
        reconnect) starts at full level on both sides, so this runs from the
        periodic check too; it only writes when the PCM differs."""
        mac = self._mac()
        if not mac or not dbus_bluez.available():
            return
        path = bt_pcm_path(mac)
        packed = pack_volume(*bt_levels(self.settings()["bt_pan"], self._bt_main_db()))
        if self._bt_pan_applied == (path, packed) and packed == FULL_VOLUME:
            return  # where every transport starts; anything else is looked at each time
        try:
            if not dbus_bluez.get_property(path, PCM_IFACE, "SoftVolume", bus_name=BLUEALSA):
                # bluealsa runs with --a2dp-volume: its volume is the speaker's own,
                # one figure, so there is no balance to set.
                self._bt_pan_applied = (path, packed)
                return
            current = int(dbus_bluez.get_property(path, PCM_IFACE, "Volume", bus_name=BLUEALSA))
            if current != packed:
                dbus_bluez.set_property(path, PCM_IFACE, "Volume", "q", packed, bus_name=BLUEALSA)
            self._bt_pan_applied = (path, packed)
        except Exception:  # noqa: BLE001 - no PCM yet (not connected), bluealsa restarting
            self._bt_pan_applied = None

    # --- main volume while the FM transmitter is on ---------------------------------

    def _bt_main_db(self) -> float | None:
        """The main volume on bluealsa's software volume: only while split, and
        not when the speaker's own volume already is the main one."""
        if not main_volume.split() or self.player.main_on_speaker():
            return 0.0
        return main_volume.to_db(main_volume.level(self._cfg_get))

    def _main_signature(self) -> tuple:
        split = main_volume.split()
        return (
            split,
            main_volume.level(self._cfg_get) if split else None,
            self.player.main_on_speaker() if split else None,
            tuple(self._sinks or ()),
            self._mac(),
        )

    def apply_main(self, force: bool = False) -> None:
        """Put the main volume where it belongs now. Runs every check, but only
        acts on a change: the transmitter switched on or off, the slider moved,
        the outputs or the speaker changed."""
        with self._lock:
            sig = self._main_signature()
            before, self._main_sig = self._main_sig, sig
            if sig == before and not force:
                if self._softvol_pending:
                    self._apply_softvol()
                return
            split = sig[0]
            if before is not None and before[0] != split:
                print(f"outputs: FM transmitter {'on' if split else 'off'}: main volume "
                      f"{'on each output, mpv at 100 %' if split else 'back on mpv'}", flush=True)
            if self.mpv.available():
                try:
                    if split:
                        self.mpv.set_volume(100)
                    elif before is not None and before[0]:
                        self.mpv.set_volume(self.player.desired_mpv_volume())
                except (MpvError, OSError):
                    self._main_sig = before  # mpv was busy: again at the next check
            self.usb.apply_mixer()
            self.hdmi.apply_mixer()
            self.codec.apply_mixer()
            self._apply_softvol()
            self._bt_pan_applied = None
            self.apply_bt_pan()

    def _apply_softvol(self) -> None:
        """The softvol stage of a USB card without a mixer (wired.sinks). ALSA
        makes its control when the stage first opens, so retry until then."""
        if not any(n.startswith("safydo_usbvol:") for n in (self._sinks or ())):
            self._softvol_pending = False
            return
        self._softvol_pending = not main_volume.set_softvol(main_volume.wired_db(self._cfg_get))

    # --- route -------------------------------------------------------------------

    def output_changed(self) -> None:
        """A wired output was switched on or off in Settings."""
        self.check(force=True)

    def _watch_cards(self) -> bool:
        """Notice wired cards that were switched, plugged in or pulled out. True
        when that needed a new mpv, so there is nothing left to check."""
        now = time.monotonic()
        if self._mixer_at and now >= self._mixer_at:
            self._mixer_at = 0.0
            self.usb.apply_mixer()
            self.hdmi.apply_mixer()
        names = wired.sinks(self._cfg_get)
        before, self._sinks = self._sinks, names
        wired.write_sinks(names)  # codec_tap.py follows this while it plays
        if names == before:
            return False
        self.usb.plugged()
        self._mixer_at = now + MIXER_SETTLE_S
        if before is None or bool(before) == bool(names):
            return False
        # The first wired output, or the last one gone: the volume and the whole
        # route change hands (wired <-> Bluetooth or none), so mpv starts again.
        print(f"outputs: wired cards {before} -> {names}", flush=True)
        try:
            self._restart()
        except Exception:
            self._sinks = before  # nothing was moved yet: again at the next check
            raise
        return True

    def _was_playing(self) -> bool:
        """Something played just now, and the user did not press Stop since: an
        idle mpv after a user Stop looks the same as one whose output died."""
        stopped = getattr(self.player, "stopped_at", 0.0)
        now = time.monotonic()
        recent = now - self._last_playing < RESUME_WINDOW_S or now < self._return_until
        return recent and stopped < self._last_playing

    def _resume(self, live_input: str | None) -> None:
        if live_input:
            self.codec.play(live_input)
        else:
            self.player.resume_last()

    def _restart(self) -> None:
        from backend.services.audio_verify import restart_mpv_service  # noqa: PLC0415

        self._note_playing()
        playing, live_input = self._was_playing(), self.codec.listening
        self._bt_pan_applied = None
        up = restart_mpv_service(self.mpv)
        self._return_until = 0.0
        if up:
            try:
                self.player.enforce_mute()  # before anything sounds
            except (MpvError, OSError):
                pass
        if not playing:
            return
        try:
            if not up:
                raise MpvError("the player has no output")
            self._resume(live_input)
            self.last_error = ""
        except (MpvError, OSError, ValueError) as exc:
            # No output left (the card is gone, no speaker): wait for one.
            self.last_error = f"output change: {exc}"[:200]
            self._return_until = time.monotonic() + RETURN_WINDOW_S

    def _note_playing(self) -> None:
        try:
            if (
                self.mpv.available()
                and not self.mpv.get_property_safe("idle-active", True)
                and not self.mpv.get_property_safe("pause", True)
            ):
                self._last_playing = time.monotonic()
                self.player.note_spot()
        except OSError:
            pass  # mpv is busy, e.g. with the card just pulled out: the last note counts

    def check(self, force: bool = False) -> None:
        """Move mpv when the route it is on is no longer the one to use (a
        speaker or a sound card came or went, a new speaker delay)."""
        with self._lock:
            self.apply_bt_pan()
            if self._watch_cards():
                return
            self.apply_main()
            if not self.mpv.available():
                return
            try:
                self.player.enforce_mute()  # a restarted mpv starts unmuted
            except (MpvError, OSError):
                pass
            self._note_playing()
            wanted = wanted_device(self._cfg_get)
            actual = str(self.mpv.get_property_safe("audio-device") or "")
            now = time.monotonic()
            together = bool(wanted and wanted.startswith("alsa/safydo_multi"))
            if not together:
                self._join_since = None
            elif self._join_since is None:
                self._join_since = now
            if wanted is None or device_matches(actual, wanted):
                # None: no wired output, and _watch_cards made that restart.
                # On the right device with an output open: an earlier failed
                # move is over (its fallback restart recovered it), so its
                # message must not stay in the panel for good.
                if self.last_error.startswith("output change:") and self.mpv.get_property_safe("current-ao"):
                    self.last_error = ""
                return
            if "'null'" in repr(self.mpv.get_property_safe("ao")) and now >= self._null_retry_at:
                self._null_retry_at = now + 60.0
                self._restart()  # started without an output: it takes no device
                return
            joining = together and "safydo_multi" not in actual
            if joining and not force and now - self._join_since < JOIN_SETTLE_S:
                return
            was_playing = self._was_playing()
            if together:
                self.write_target()
            self._move(wanted, was_playing)

    def _move(self, wanted: str, was_playing: bool) -> None:
        """Point the running mpv at the new device and reopen its output: no
        restart, so the stream, its cache and the rewind stay (a restart was
        several seconds of silence and "Player not ready" in the UI)."""
        from backend.services.audio_verify import restart_mpv_service  # noqa: PLC0415

        live_input = self.codec.listening
        try:
            # Setting the device reopens the output by itself. An extra
            # ao-reload opened it twice in a row (two relays, two speaker
            # opens); only an output that failed outright needs one.
            self.mpv.set_property("audio-samplerate", wired.forced_rate(wanted))
            self.mpv.set_property("audio-device", wanted)
            idle = bool(self.mpv.get_property_safe("idle-active", True))
            if not idle:
                time.sleep(0.3)
                if not self.mpv.get_property_safe("current-ao"):
                    self.mpv.command("ao-reload")
            self._bt_pan_applied = None
            if idle and was_playing:
                # The old output died under it (speaker gone) and mpv stopped.
                self._resume(live_input)
            self.last_error = ""
        except (MpvError, OSError, ValueError) as exc:
            self.last_error = f"output change: {exc}"[:200]
            if restart_mpv_service(self.mpv) and was_playing:  # the old way, as a fallback
                try:
                    self.player.resume_last()
                except (MpvError, OSError, ValueError):
                    pass

    # Left: 440 Hz for 1.5 s; then right: 660 Hz from 2 to 3.5 s. Generated by
    # mpv itself (lavfi), so it goes through the same route as the music.
    TEST_TONE = (
        "av://lavfi:aevalsrc=exprs="
        "'0.4*sin(2*PI*440*t)*lt(t,1.5)|0.4*sin(2*PI*660*t)*gte(t,2)*lt(t,3.5)'"
        ":s=44100:d=4"
    )

    def channel_test(self) -> dict:
        """A low tone on the left channel, then a higher one on the right, with
        the line out and the USB card stereo and centred for the moment (no mono
        mix, no balance). Hearing both in both speakers is then the cable or
        the speakers, not the settings. Then the saved mixer and what was
        playing come back."""
        if not (self.codec.settings()["line_out"] or wired.usb_card(self._cfg_get) or wired.hdmi_sink(self._cfg_get)):
            raise ValueError("switch the line out, a USB sound card or HDMI sound on first")
        if self._testing:
            return {"running": True}
        self._testing = True
        threading.Thread(target=self._channel_test, daemon=True, name="channel-test").start()
        return {"running": True}

    def _channel_test(self) -> None:
        mpv = self.mpv
        prev_path = mpv.get_property_safe("path")
        prev_pos = mpv.get_property_safe("playback-time")
        was_paused = bool(mpv.get_property_safe("pause", True))
        was_live = self.codec.listening
        muted = bool(mpv.get_property_safe("mute", False))
        try:
            self.codec.apply_mixer({"line_out_pan": 0, "speaker_channel_line_out": "right"})
            self.usb.apply_mixer(pan=0)
            if muted:
                mpv.set_property("mute", False)
            # Not looped: a playlist's loop-playlist=inf would restart the tone.
            mpv.set_property("loop-playlist", "no")
            mpv.load(self.TEST_TONE, "replace")
            mpv.pause(False)
            time.sleep(4.3)
        except (MpvError, OSError, ValueError) as exc:
            self.last_error = f"channel test: {exc}"[:200]
        finally:
            self.codec.apply_mixer()
            self.usb.apply_mixer()
            try:
                if muted:
                    mpv.set_property("mute", True)
                if was_live:
                    self.codec.play(was_live)
                elif prev_path and not str(prev_path).startswith("av://lavfi:aevalsrc"):
                    # Through the player, not a bare load: a link playlist keeps
                    # its queue, a link its options (cookies, impersonation).
                    saved = self.player.saved_state()
                    if self.player.resume_last() is None:
                        mpv.load(prev_path, "replace")  # FM: the FIFO as it was
                    if prev_pos and saved.get("source") in ("usb", "link", "recording") and not self.player._is_live(saved):
                        time.sleep(1.0)
                        mpv.command("seek", prev_pos, "absolute")
                    mpv.pause(was_paused)
                else:
                    mpv.stop()
            except (MpvError, OSError, ValueError) as exc:
                self.last_error = f"channel test: {exc}"[:200]
            self._testing = False

    def start(self) -> None:
        if self._thread is not None:
            return
        self.write_target()

        def loop() -> None:
            while True:
                time.sleep(CHECK_EVERY)
                try:
                    self.check()
                    if self.last_error.startswith("check:"):
                        self.last_error = ""
                except Exception as exc:  # noqa: BLE001 - never let the watcher die
                    self.last_error = f"check: {exc}"[:200]

        self._thread = threading.Thread(target=loop, daemon=True, name="outputs-route")
        self._thread.start()

    # --- state -------------------------------------------------------------------

    def mode(self) -> str:
        """together | wired | bluetooth | none, from the device mpv is on."""
        actual = str(self.mpv.get_property_safe("audio-device") or "") if self.mpv.available() else ""
        if "safydo_multi" in actual:
            return "together"
        if wired.is_wired(actual):
            return "wired"
        if "DEV=" in actual:
            return "bluetooth"
        return "none"

    @staticmethod
    def tap_status() -> dict | None:
        try:
            data = json.loads(TAP_STATUS.read_text())
        except (OSError, ValueError):
            return None
        if not isinstance(data, dict) or time.time() - float(data.get("t") or 0) > 5:
            return None
        return data

    def state(self) -> dict:
        from backend.textsafe import display  # noqa: PLC0415

        s = self.settings()
        codec = self.codec.state()
        cs = codec["settings"]
        usb = self.usb.state()
        hdmi = self.hdmi.state()
        mac = self._mac()
        connected = bool(mac) and bool(device_connected(mac))
        remote = speaker_has_remote_volume(mac) if connected else None
        mode = self.mode()
        return {
            "mode": mode,
            "together": s["together"],
            "together_possible": together_possible(),
            "wired_delay_ms": s["wired_delay_ms"],
            "hdmi_delay_ms": s["hdmi_delay_ms"],
            "delay_range": {"min": DELAY_RANGE[0], "max": DELAY_RANGE[1]},
            "bt_delay_ms": s["bt_delay_ms"],
            "bt_delay_range": {"min": BT_DELAY_RANGE[0], "max": BT_DELAY_RANGE[1]},
            "wired_volume": s["wired_volume"],
            "bluetooth": {
                "connected": connected,
                "name": display(device_prop(mac, "Alias") or "") if connected else "",
                "playing": mode in ("bluetooth", "together"),
                # The speaker's own volume: its slider only while it plays next to
                # a wired output (alone, the main volume already is this).
                "volume": read_hw_volume(mac) if connected else None,
                "remote_volume": remote,
                "pan": s["bt_pan"],
            },
            "line_out": {
                "present": codec["present"],
                "on": cs["line_out"],
                "db": cs["line_out_db"],
                "range": codec["ranges"]["line_out_db"],
                "pan": cs["line_out_pan"],
            },
            "speaker": {
                "present": codec["present"],
                "on": cs["speaker"],
                "db": cs["speaker_db"],
                "range": codec["ranges"]["speaker_db"],
                "channel": cs["speaker_channel"],
                "channel_line_out": cs["speaker_channel_line_out"],
                "channel_effective": codec["speaker_channel_effective"],
            },
            "usb": usb,
            "hdmi": hdmi,
            "tap": self.tap_status() if mode in ("together", "wired") else None,
            "error": self.last_error or codec.get("error") or usb["error"] or hdmi["error"] or "",
        }
