"""Raspberry Pi Codec Zero (DA7213): wired outputs and inputs (docs/codec-zero.md).

Four features, each off until switched on in Settings -> Hardware:

- **Line out** (AUX OUT pads P2, the codec's headphone driver) and the **mono
  speaker** (onboard amplifier, fed from the codec's line output). With either
  on, mpv plays to the Codec Zero instead of the Bluetooth speaker
  (mpv_daemon.sh), and the main volume is mpv's own.
- **Line in** (AUX IN pads P1) and the onboard **microphone** are sources, like
  the FM tuner: arecord -> FIFO -> mpv (audio-player-codec-capture.service).
  An input is routed into the ADC only while it is the one playing, so an idle
  input adds no noise.

The mixer settings come from Raspberry Pi's own state files
(github.com/raspberrypi/Pi-Codec): one base, plus the controls each feature
switches. Levels are stored in dB and set with amixer's dB syntax.
"""

from __future__ import annotations

import cmath
import json
import math
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from backend.services import wired
from backend.services.mpv import MpvError
from backend.services.radio import raw_pcm_options

FIFO = "/run/audio-player/codec.fifo"
CAPTURE_UNIT = "audio-player-codec-capture.service"

INPUTS = ("line_in", "mic")
INPUT_NAMES = {"line_in": "Line in", "mic": "Microphone"}

DEFAULTS: dict[str, Any] = {
    "line_out": False,
    "speaker": False,
    "line_in": False,
    "mic": False,
    "line_out_db": -8.0,  # Pi-Codec state files: Headphone 49
    "speaker_db": 0.0,  # Lineout 48
    # What is plugged into line in (LINE_IN_TYPES): it sets the gain stages,
    # the filters, and which of the per-type levels below is in use.
    "line_in_type": "line",
    "line_in_db_line": -51.0,
    "line_in_db_phone": -45.0,
    "line_in_db_phono": -15.0,
    "mic_db": 24.0,  # Mic 2 5 (OnboardMIC_record)
    # Automatic level (AGC): the DA7213's own ALC, per input, off by default.
    # It keeps the recorded level between agc_target_db - AGC_WINDOW_DB and
    # agc_target_db, adding at most agc_max_gain_db (and taking off as much).
    "line_in_agc": False,
    "mic_agc": False,
    "agc_target_db": -18.0,
    "agc_max_gain_db": 24.0,
    "line_out_pan": 0,  # -100 left .. 100 right, on the headphone driver's L/R gains
    "speaker_channel": "mix",  # mix | left | right
    # With the line out on too. Right keeps the line out stereo; mix or left
    # make it mono (both channels carry what the speaker gets).
    "speaker_channel_line_out": "right",
    # Green LED with the line out on, red with the speaker on, brightness by
    # volume (codec_leds.py).
    "leds": True,
    "led_brightness": 100,  # % ceiling, for a dark room
    "button_single": "play_pause",
    "button_double": "next_favorite",
    "button_long": "mute",
}
SPEAKER_CHANNELS = ("mix", "left", "right")

# Line in by source. Measured on a 3 A+: a phone's headphone out at full volume
# peaks at -2 dBFS with Aux at -48 dB and the input mixer at +6 dB, so a line
# source sits near the bottom of the Aux range. Line and phone therefore run
# the mixer at its lowest (-4.5 dB, index 0), which leaves 10.5 dB more Aux
# above the floor (below index 17 the Aux amp is nearly off, not -54 dB). The
# levels are starting points; each type remembers the one the user sets.
#   mixin: Mixin PGA index (-4.5 dB + 1.5 dB steps); hpf: ADC high-pass;
#   riaa: the RIAA playback curve in mpv (a turntable's magnetic cartridge).
LINE_IN_TYPES: dict[str, dict[str, Any]] = {
    "line": {"name": "Line level", "mixin": 0, "hpf": "Fs/24000", "riaa": False},
    "phone": {"name": "Phone / headphone out", "mixin": 0, "hpf": "Fs/24000", "riaa": False},
    # 16 Hz rumble filter: the RIAA curve lifts 20 Hz by 19 dB.
    "phono": {"name": "Turntable (phono)", "mixin": 7, "hpf": "Fs/3000", "riaa": True},
}
MIC_MIXIN = 7  # +6 dB, Raspberry Pi's mic state file


def riaa_filter(rate: int) -> str:
    """The RIAA playback curve (3180/318/75 us) as one biquad for mpv: matched
    poles and zero plus a second zero placed so the curve holds to 20 kHz
    (within 0.35 dB from 20 Hz to 20 kHz at 44.1 and 48 kHz; ffmpeg's own
    aemphasis is 10 dB low at 20 kHz). 0 dB at 1 kHz."""
    t1, t2, t3 = 3180e-6, 318e-6, 75e-6
    p1, p2, z1 = math.exp(-1 / (rate * t1)), math.exp(-1 / (rate * t3)), math.exp(-1 / (rate * t2))
    r = {44100: -0.165, 48000: -0.151}.get(rate, -0.15)
    z = cmath.exp(2j * math.pi * 1000 / rate)
    g = 1 / abs((1 - z1 / z) * (1 - r / z) / ((1 - p1 / z) * (1 - p2 / z)))
    b = (g, -g * (z1 + r), g * z1 * r)
    a = (-(p1 + p2), p1 * p2)
    return (
        f"biquad=b0={b[0]:.10f}:b1={b[1]:.10f}:b2={b[2]:.10f}:a0=1:a1={a[0]:.10f}:a2={a[1]:.10f}"
    )

# What the board's button (GPIO 27) can do; executed by main.py _button_action.
BUTTON_ACTIONS = (
    "none",
    "play_pause",
    "next_station",
    "prev_station",
    "next_favorite",
    "mute",
    "volume_up",
    "volume_down",
    "bluetooth",
    "together",
    "line_out",
    "speaker",
    "line_in",
    "mic",
    "leds",
    "shutdown",
)
BUTTON_PRESSES = ("button_single", "button_double", "button_long")
# (min, max, step) in dB, from the driver's TLV (amixer cget).
RANGES = {
    "line_out_db": (-57.0, 6.0, 1.0),
    "speaker_db": (-48.0, 15.0, 1.0),
    "line_in_db": (-52.5, 12.0, 1.5),  # the level of the type in use
    "mic_db": (-6.0, 36.0, 6.0),
    "agc_target_db": (-30.0, -6.0, 1.5),
    "agc_max_gain_db": (6.0, 42.0, 6.0),
}
SWITCHES = ("line_out", "speaker", "line_in", "mic")
AGC_SWITCHES = ("line_in_agc", "mic_agc")
# The ALC holds the level inside a window: below its bottom it adds gain, above
# its top it takes gain off. 9 dB keeps it from pumping on every word.
AGC_WINDOW_DB = 9.0
# Quieter than this is treated as silence (room noise, an unplugged input): no
# gain is added for it, so the hiss is not pulled up to the target.
AGC_NOISE_DB = -66.0
# Measured by scripts/codec_meter.py while a live input plays.
LEVEL_FILE = Path("/run/audio-player/codec_level.json")
# Which input the capture carries, for codec_meter.py (mic: mono).
INPUT_FILE = Path("/run/audio-player/codec_input")
# The capture's rate, for codec_capture.sh: the rate codec_tap.py already plays
# at when all outputs play together. The codec runs one clock both ways, so a
# capture at 48 kHz made ALSA resample the tap's 44.1 kHz copy (linearly).
RATE_FILE = Path("/run/audio-player/codec_rate")
TAP_FILE = Path("/run/audio-player/codec_tap.json")
RATES = (32000, 44100, 48000, 88200, 96000)

# Always set: the playback and capture paths of every Pi-Codec state file.
BASE = [
    "cset name='DAC Left Source MUX' 'DAI Input Left'",
    "cset name='DAC Right Source MUX' 'DAI Input Right'",
    "cset name='DAI Left Source MUX' 'ADC Left'",
    "cset name='DAI Right Source MUX' 'ADC Right'",
    "cset name='DAC Switch' on,on",
    "cset name='DAC Volume' 112,112",
    "cset name='DAC Soft Mute Switch' off",
    "cset name='Mixout Left DAC Left Switch' on",
    "cset name='Mixout Right DAC Right Switch' on",
    "cset name='ADC Switch' on,on",
    "cset name='ADC Volume' 112,112",
    "cset name='Mixin PGA Switch' on,on",
    "cset name='Mic 2 Amp Source MUX' 'Differential'",
]


def _on(flag: bool) -> str:
    return "on" if flag else "off"


def card() -> str | None:
    return wired.codec_card()


def _flag(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def validate(changes: dict) -> dict:
    out: dict[str, Any] = {}
    for key, value in changes.items():
        if key in SWITCHES or key in AGC_SWITCHES or key == "leds":
            if not isinstance(value, bool):
                raise ValueError(f"{key} must be true or false")
            out[key] = value
        elif key == "line_out_pan":
            try:
                pan = int(round(float(value)))
            except (TypeError, ValueError):
                raise ValueError("line_out_pan must be a number") from None
            if not -100 <= pan <= 100:
                raise ValueError("line_out_pan must be -100 to 100")
            out[key] = pan
        elif key in BUTTON_PRESSES:
            if value not in BUTTON_ACTIONS:
                raise ValueError(f"{key}: unknown action")
            out[key] = value
        elif key == "led_brightness":
            try:
                pct = int(round(float(value)))
            except (TypeError, ValueError):
                raise ValueError("led_brightness must be a number") from None
            if not 5 <= pct <= 100:
                raise ValueError("led_brightness must be 5 to 100")
            out[key] = pct
        elif key == "line_in_type":
            if value not in LINE_IN_TYPES:
                raise ValueError("line_in_type must be " + ", ".join(LINE_IN_TYPES))
            out[key] = value
        elif key in ("speaker_channel", "speaker_channel_line_out"):
            if value not in SPEAKER_CHANNELS:
                raise ValueError(f"{key} must be mix, left or right")
            out[key] = value
        elif key in RANGES:
            lo, hi, step = RANGES[key]
            try:
                db = float(value)
            except (TypeError, ValueError):
                raise ValueError(f"{key} must be a number") from None
            if not lo <= db <= hi:
                raise ValueError(f"{key} must be {lo:g} to {hi:g} dB")
            out[key] = round(lo + round((db - lo) / step) * step, 1)
        else:
            raise ValueError(f"unknown setting {key}")
    return out


def pan_gains(pan: int) -> tuple[float, float]:
    """(left, right) amplitude for a pan of -100..100: the far side fades
    linearly, the near side keeps full level (a balance control)."""
    pan = max(-100, min(100, int(pan)))
    return (1.0 - pan / 100 if pan > 0 else 1.0, 1.0 + pan / 100 if pan < 0 else 1.0)


def _side_db(base_db: float, gain: float, floor: float) -> float | None:
    """base + 20 log10(gain), None for silence (that side is switched off)."""
    if gain <= 0:
        return None
    return max(floor, round(base_db + 20 * math.log10(gain)))


def speaker_channel_effective(s: dict) -> str:
    """What the mono speaker gets. Its amplifier is fed from the codec's right
    output mixer only, so the choice is what the right DAC plays: the L+R mix,
    the left input or the right one. The line out shares those DACs: with it
    on, right keeps it stereo, and mix or left make it mono, so that case has
    its own setting (default right)."""
    if s["line_out"]:
        return s.get("speaker_channel_line_out") or "right"
    return s.get("speaker_channel") or "mix"


def _alc_threshold(db: float) -> int:
    """dBFS as the ALC threshold controls count it: -94.5 dB + 1.5 dB steps."""
    return max(0, min(63, round((db + 94.5) / 1.5)))


def agc_active(s: dict, listening: str | None) -> bool:
    return listening in INPUTS and bool(s.get(f"{listening}_agc"))


def alc_commands(s: dict, listening: str | None) -> list[str]:
    """The DA7213's ALC for the input that plays, or off. Parameters first,
    the switch last (turning it on runs the driver's offset calibration)."""
    if not agc_active(s, listening):
        return ["cset name='ALC Switch' off,off"]
    target = float(s["agc_target_db"])
    gain_steps = int(round(float(s["agc_max_gain_db"]) / 6))
    return [
        f"cset name='ALC Max Threshold Volume' {_alc_threshold(target)}",
        f"cset name='ALC Min Threshold Volume' {_alc_threshold(target - AGC_WINDOW_DB)}",
        f"cset name='ALC Noise Threshold Volume' {_alc_threshold(AGC_NOISE_DB)}",
        f"cset name='ALC Max Gain Volume' {gain_steps}",
        f"cset name='ALC Max Attenuation Volume' {gain_steps}",
        # Fast down (a shout must not clip), slow up (no breathing on pauses).
        "cset name='ALC Attack Rate' '704/fs'",
        "cset name='ALC Release Rate' '11264/fs'",
        "cset name='ALC Hold Time' '3968/fs'",
        "cset name='ALC Switch' on,on",
    ]


def mixer_commands(s: dict, listening: str | None, main_db: float | None = 0.0) -> list[str]:
    """`main_db`: the main volume, added to both outputs while the FM
    transmitter is on (main_volume.py); None = 0 %. An output pushed under its
    gain's floor is switched off."""
    line_out, speaker = s["line_out"], s["speaker"]
    if main_db is None:
        line_out = speaker = False
    elif main_db:
        s = dict(s)
        s["line_out_db"] = s["line_out_db"] + main_db
        if s["speaker_db"] + main_db < RANGES["speaker_db"][0]:
            speaker = False
        s["speaker_db"] = max(RANGES["speaker_db"][0], round(s["speaker_db"] + main_db))
        if s["line_out_db"] < RANGES["line_out_db"][0]:
            line_out = False
    line_in = listening == "line_in"
    mic = listening == "mic"
    kind = LINE_IN_TYPES.get(s.get("line_in_type"), LINE_IN_TYPES["line"])
    mixin = kind["mixin"] if line_in else MIC_MIXIN
    hpf = kind["hpf"] if line_in else ("Fs/3000" if mic else "Fs/24000")
    floor = RANGES["line_out_db"][0]
    gl, gr = pan_gains(s.get("line_out_pan") or 0)
    left_db = _side_db(s["line_out_db"], gl, floor)
    right_db = _side_db(s["line_out_db"], gr, floor)
    channel = speaker_channel_effective(s) if speaker else "right"
    cmds = list(BASE)
    cmds += [
        f"cset name='Mixin PGA Volume' {mixin},{mixin}",
        f"cset name='HP Jack Switch' {_on(line_out)}",
        f"cset name='Headphone Switch' {_on(line_out and left_db is not None)},{_on(line_out and right_db is not None)}",
        f"sset 'Headphone' {left_db if left_db is not None else floor}dB,{right_db if right_db is not None else floor}dB",
        f"cset name='Lineout Switch' {_on(speaker)}",
        f"sset 'Lineout' {s['speaker_db']}dB",
        # The speaker is mono and hangs off the right channel. Mix: both
        # channels into it (as Raspberry Pi's speaker setup does). Left: the
        # right DAC plays the left input. Either turns the line out mono when
        # it is on (speaker_channel_effective).
        f"cset name='DAC Mono Switch' {_on(channel == 'mix')},{_on(channel == 'mix')}",
        f"cset name='DAC Right Source MUX' '{'DAI Input Left' if channel == 'left' else 'DAI Input Right'}'",
        f"cset name='AUX Jack Switch' {_on(line_in)}",
        f"cset name='Aux Switch' {_on(line_in)},{_on(line_in)}",
        f"sset 'Aux' {s['line_in_db']}dB",
        f"cset name='Mixin Left Aux Left Switch' {_on(line_in)}",
        f"cset name='Mixin Right Aux Right Switch' {_on(line_in)}",
        f"cset name='Onboard MIC Switch' {_on(mic)}",
        f"cset name='Mic 2 Switch' {_on(mic)}",
        f"sset 'Mic 2' {s['mic_db']}dB",
        f"cset name='Mixin Left Mic 2 Switch' {_on(mic)}",
        f"cset name='Mixin Right Mic 2 Switch' {_on(mic)}",
        # DC blocking. The mic's bias drifts below 1 Hz at about -34 dBFS, which
        # the lowest cutoff (Fs/24000, 2 Hz) leaves in; Fs/3000 (16 Hz) takes it
        # out (measured: DC -0.019 -> -0.0007). Line in keeps 2 Hz: all its bass.
        "cset name='ADC HPF Switch' on",
        f"cset name='ADC HPF Cutoff' '{hpf}'",
        "cset name='Mic 1 Switch' off",
        "cset name='Mixin Left Mic 1 Switch' off",
        "cset name='Mixin Right Mic 1 Switch' off",
    ]
    # Off before the gains are set (so the saved mic/aux gain is what stays),
    # on after them (it then works from those).
    alc = alc_commands(s, listening)
    if alc == ["cset name='ALC Switch' off,off"]:
        cmds = alc + cmds
    else:
        cmds += alc
    return cmds


class CodecZero:
    def __init__(self, player, cfg_get: Callable, cfg_set: Callable, restart_output: Callable[[], None]) -> None:
        self.player = player
        self.mpv = player.mpv
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        self._restart_output = restart_output
        self._lock = threading.RLock()
        self.listening: str | None = None
        self._rate = 48000  # the capture's rate while an input plays
        self.last_error = ""

    # --- settings ------------------------------------------------------------

    def settings(self) -> dict:
        out = dict(DEFAULTS)
        for key, default in DEFAULTS.items():
            value = self._cfg_get(f"codec_zero.{key}")
            if value is None or value == "":
                continue
            if isinstance(default, bool):
                out[key] = _flag(value)
            elif isinstance(default, str):
                if key in BUTTON_PRESSES:
                    allowed = BUTTON_ACTIONS
                elif key == "line_in_type":
                    allowed = tuple(LINE_IN_TYPES)
                else:
                    allowed = SPEAKER_CHANNELS
                out[key] = str(value) if str(value) in allowed else default
            elif isinstance(default, int):
                try:
                    out[key] = max(-100, min(100, int(round(float(value)))))
                except (TypeError, ValueError):
                    pass
            else:
                try:
                    out[key] = float(value)
                except (TypeError, ValueError):
                    pass
        # The level in use is the one of the selected type.
        out["line_in_db"] = out[f"line_in_db_{out['line_in_type']}"]
        return out

    @staticmethod
    def output_on_with(s: dict) -> bool:
        return bool(s["line_out"] or s["speaker"])

    def update(self, changes: dict) -> dict:
        clean = validate(changes)
        with self._lock:
            before = self.settings()
            # line_in_db is stored per type: under the type chosen in this
            # same change, or else the current one.
            if "line_in_db" in clean:
                kind = clean.get("line_in_type", before["line_in_type"])
                clean[f"line_in_db_{kind}"] = clean.pop("line_in_db")
            for key, value in clean.items():
                self._cfg_set(f"codec_zero.{key}", ("true" if value else "false") if isinstance(value, bool) else str(value))
            after = self.settings()
            if self.listening and not after[self.listening]:
                self._release_locked()
                try:
                    self.mpv.stop()
                except (MpvError, OSError):
                    pass
            self.apply_mixer()
            if self.listening == "line_in" and self._input_filters():
                self.player.refresh_audio_filters()
        if self.output_on_with(before) != self.output_on_with(after):
            self._restart_output()  # outside the lock: it takes the outputs' own
        return self.state()

    # --- filters and rate ----------------------------------------------------

    def _input_filters(self) -> bool:
        """The RIAA curve in front of the EQ while a turntable plays. True when
        mpv's filters need re-applying. Leaves anyone else's pre-filters (the
        FM tuner's mono) alone."""
        eq = self.player.eq
        ours = [f for f in eq.pre_filters if f.startswith("biquad=")]
        want: list[str] = []
        if self.listening == "line_in" and LINE_IN_TYPES[self.settings()["line_in_type"]]["riaa"]:
            want = [riaa_filter(self._rate)]
        if ours == want:
            return False
        eq.pre_filters = [f for f in eq.pre_filters if not f.startswith("biquad=")] + want
        return True

    def _capture_rate(self) -> int:
        """The tap's rate when mpv plays to every output at once, else 48 kHz
        (mpv then resamples where needed, with its own good resampler)."""
        try:
            device = str(self.mpv.get_property_safe("audio-device") or "")
        except (MpvError, OSError):
            device = ""
        if "safydo_multi" in device or device == wired.WIRED_DEVICE:
            try:
                rate = int(json.loads(TAP_FILE.read_text()).get("rate") or 0)
            except (OSError, ValueError, TypeError, AttributeError):
                rate = 0
            if rate in RATES:
                return rate
        return 48000

    # --- mixer ---------------------------------------------------------------

    def apply_mixer(self, overrides: dict | None = None) -> None:
        """The saved settings, or for a moment those with `overrides` (the
        line out's channel test)."""
        c = card()
        if c is None:
            return
        s = self.settings()
        if overrides:
            s.update(overrides)
        from backend.services import main_volume  # noqa: PLC0415

        script = "\n".join(mixer_commands(s, self.listening, main_volume.wired_db(self._cfg_get))) + "\n"
        try:
            proc = subprocess.run(
                ["amixer", "-c", c, "-q", "-s"],
                input=script,
                capture_output=True,
                text=True,
                errors="replace",
                timeout=10,
                check=False,
            )
            if proc.returncode != 0:
                self.last_error = f"mixer: {proc.stderr.strip()[:200]}"
        except (OSError, subprocess.SubprocessError) as exc:
            self.last_error = f"mixer: {exc}"

    def input_level(self) -> dict | None:
        """The live input's level as codec_meter.py measured it (dBFS), for
        the UI's input meters. None when no input plays; stale when the meter
        has not written for a second (the capture stalled or mpv is paused)."""
        which = self.listening
        if which is None:
            return None
        try:
            st = LEVEL_FILE.stat()
            data = json.loads(LEVEL_FILE.read_text())
        except (OSError, ValueError):
            return {"input": which, "stale": True}
        if time.time() - st.st_mtime > 1.0:
            return {"input": which, "stale": True}
        return {
            "input": which,
            "stale": False,
            "peak": data.get("peak"),
            "rms": data.get("rms"),
            "clip": bool(data.get("clip")),
        }

    def boot(self) -> None:
        self.adopt()
        self.apply_mixer()

    def adopt(self) -> None:
        """After a backend restart: `listening` lives only in memory, but mpv
        and the capture keep running. Take a live input back, or leave raw PCM
        mode: left on, the next station is decoded as PCM (loud noise)."""
        try:
            if not self.mpv.available() or str(self.mpv.get_property_safe("path") or "") != FIFO:
                return
            which = (self.player.saved_state().get("meta") or {}).get("input")
            active = subprocess.run(
                ["systemctl", "is-active", "--quiet", CAPTURE_UNIT], capture_output=True, timeout=10, check=False
            ).returncode == 0
            if active and which in INPUTS:
                self.listening = which
                try:
                    self._rate = int(RATE_FILE.read_text())
                except (OSError, ValueError):
                    self._rate = 48000
                if self._input_filters():
                    self.player.refresh_audio_filters()
                return
            self._systemctl("stop", CAPTURE_UNIT)
            self.mpv.stop()
            raw_pcm_options(self.player, False)
            self.player.refresh_audio_filters()
        except (MpvError, OSError, subprocess.SubprocessError) as exc:
            self.last_error = f"adopt: {exc}"[:200]

    # --- inputs as sources ---------------------------------------------------

    @staticmethod
    def _systemctl(*args: str) -> None:
        try:
            subprocess.run(["systemctl", *args], capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    def play(self, which: str) -> dict:
        from backend.services.audio_verify import ensure_playback_ready  # noqa: PLC0415

        if which not in INPUTS:
            raise ValueError("input must be line_in or mic")
        if card() is None:
            raise ValueError("no Codec Zero found")
        if not self.settings()[which]:
            raise ValueError(f"{INPUT_NAMES[which]} is switched off (Settings -> Hardware)")
        # Another source (the FM tuner, a stream) gives way first.
        self.player._leave_radio()
        with self._lock:
            ensure_playback_ready(self.mpv, self._cfg_get, self.player.install_dir)
            self.player.enforce_mute()  # a restarted mpv, before anything sounds
            self._systemctl("stop", CAPTURE_UNIT)
            # mpv must let go of the FIFO first: a new arecord that opened it
            # while mpv still held the old session's end got a broken pipe when
            # the replace closed it (mic -> line in).
            if str(self.mpv.get_property_safe("path") or "") == FIFO:
                self.mpv.stop()
            self.listening = which
            self.last_error = ""
            self.apply_mixer()
            self._systemctl("reset-failed", CAPTURE_UNIT)
            self._rate = self._capture_rate()
            try:  # codec_meter.py sends the mic as mono (left on both channels)
                INPUT_FILE.write_text(which)
                RATE_FILE.write_text(str(self._rate))
            except OSError:
                pass
            self._systemctl("start", CAPTURE_UNIT)
            try:
                raw_pcm_options(self.player, True, self._rate)
                self.mpv.load(FIFO, "replace")
                self.mpv.pause(False)
                self._check_capture()
            except Exception:
                # Back to normal mpv options: left in raw PCM mode, the next
                # station would be decoded as PCM (full-scale noise), and
                # release() no longer runs once nothing is listening.
                self.listening = None
                self._systemctl("stop", CAPTURE_UNIT)
                try:
                    if str(self.mpv.get_property_safe("path") or "") == FIFO:
                        self.mpv.stop()
                    raw_pcm_options(self.player, False)
                    self.player.refresh_audio_filters()
                except (MpvError, OSError):
                    pass
                self.apply_mixer()
                self._input_filters()
                raise
            name = f"{INPUT_NAMES[which]} (Codec Zero)"
            try:
                self.mpv.set_property("force-media-title", name)
            except (MpvError, OSError):
                pass
            self.player._write_state(source="codec", url=FIFO, meta={"name": name, "genre": "Live input", "input": which})
            self._input_filters()
            self.player.refresh_audio_filters()
        return self.state()

    def _check_capture(self) -> None:
        """arecord exits 1 on a bad open as on a normal stop (the unit takes 1 as
        success), so look: a capture that is gone after a moment failed."""
        time.sleep(0.6)
        active = subprocess.run(
            ["systemctl", "is-active", "--quiet", CAPTURE_UNIT], capture_output=True, timeout=10, check=False
        ).returncode == 0
        if active:
            return
        log = subprocess.run(
            ["journalctl", "-u", CAPTURE_UNIT, "-n", "3", "--no-pager", "-o", "cat"],
            capture_output=True, text=True, errors="replace", timeout=10, check=False,
        ).stdout.strip().splitlines()
        self.listening = None
        self.apply_mixer()
        self.last_error = f"capture did not start: {log[-1] if log else 'unknown'}"[:200]
        raise ValueError(self.last_error)

    def release(self) -> None:
        """Another source takes over, or Stop: close the capture and the input."""
        if self.listening is None:
            return
        with self._lock:
            self._release_locked()

    def _release_locked(self) -> None:
        self.listening = None
        self._systemctl("stop", CAPTURE_UNIT)
        self.apply_mixer()
        self._input_filters()
        try:
            raw_pcm_options(self.player, False)
            self.player.refresh_audio_filters()
        except (MpvError, OSError):
            pass

    def stop(self) -> dict:
        self.release()
        try:
            self.mpv.stop()
        except (MpvError, OSError):
            pass
        return self.state()

    # --- state ---------------------------------------------------------------

    def state(self) -> dict:
        c = card()
        s = self.settings()
        return {
            "present": c is not None,
            "card": c,
            "settings": s,
            "ranges": {k: {"min": lo, "max": hi, "step": st} for k, (lo, hi, st) in RANGES.items()},
            "output_active": c is not None and self.output_on_with(s),
            "speaker_channel_effective": speaker_channel_effective(s),
            "button_actions": list(BUTTON_ACTIONS),
            "listening": self.listening,
            "error": self.last_error,
        }
