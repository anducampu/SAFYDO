"""FM receiver on the GPIO header: drives the tuner and feeds its I2S audio to mpv.

Two tuners, one per board (backend/services/tuners.py): the uGreen DABBoard,
through the vendor's closed radio_cli (a one-shot process that leaves the chip
running), and the Si4705 module, native over I2C. Audio takes
arecord -> FIFO -> mpv, deliberately not mpv's own
av://alsa: ffmpeg's ALSA reader polls a non-blocking handle, which pinned a core
at 100 % and took the Bluetooth controller down within a minute on the 3 A+. The
same audio through a blocking arecord costs ~10 % of a core. See
docs/radio.md.

The chip is exposed to damage from a power cut while out of reset, so it runs
only while someone is listening: every other source, Stop, and a speaker that
stays away all shut it down. A worker thread owns the slow work, so nothing on
the 1 Hz status path ever runs radio_cli.
"""

from __future__ import annotations

import functools
import json
import os
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Callable

from backend.services.leds import radio_overlay_board, radio_overlay_configured
from backend.services.mpv import MpvError
from backend.services.rds import RdsDecoder
from backend.services.tuners import (  # noqa: F401 — re-exported for older importers
    LABELS,
    RADIO_CLI,
    RADIO_DIR,
    WIRINGPI_LIBS,
    TunerNotFound,
    make_tuner,
    parse_rds_group,
    parse_rsq,
)
from backend.textsafe import display

FIFO = "/run/audio-player/radio.fifo"
BOARDS = ("dabboard", "si4705")
# How long the Si4705's capture may take to start clocking (mpv opens the FIFO,
# then arecord starts) before the chip is released from reset.
CLOCKS_TIMEOUT_S = 5.0

FM_MIN_KHZ = 87500
FM_MAX_KHZ = 108000
FM_STEP_KHZ = 100
SEEK_TIMEOUT_S = 20.0  # a hardware seek round the whole band: 206 channels x 60 ms
SEEK_CONFIRM_S = 0.3

# Each radio_cli -r returns one RDS group from the chip's queue. Stations send
# about 11 a second and repeat themselves, so sampling is enough: quicker just
# after tuning, when everything is still unknown, then slow.
RDS_POLL_FAST_S = 0.25
RDS_POLL_SLOW_S = 1.0
RDS_FAST_FOR_S = 90.0
FROZEN_AFTER_S = 10.0
RETRY_EVERY_S = 15.0
RETRY_LIMIT = 4
# Raw PCM reaches the filter chain in tiny frames, and the VU branch then handles
# only ~40 % of them. The rest queue up inside the graph at about 3.5 MB/min for
# as long as a web page is open. Grouping them ahead of the split (50 ms here)
# keeps the branch at full rate with memory flat.
RAW_PCM_GROUP = "asetnsamples=n=2400,"
# Mono for a weak station. FM's noise sits mainly in the stereo difference signal,
# so summing L and R cancels it. Done here because radio_cli has no way to set the
# chip's own stereo controls. Keeps two channels: the Bluetooth link stays stereo.
MONO_FILTER = "lavfi=[pan=stereo|c0=0.5*c0+0.5*c1|c1=0.5*c0+0.5*c1]"
# How long the chip stays up waiting for a speaker that went away.
NO_SPEAKER_GRACE_S = 300.0
WAITING_FOR_SPEAKER = "Waiting for the speaker"

def raw_pcm_options(player, on: bool, rate: int = 48000, fmt: str = "s16le") -> None:
    """mpv set up for live raw PCM from a FIFO (stereo `fmt` at `rate`: S16 at
    48 kHz unless the Codec Zero captures at another, S32 from the Si4705), or
    back to normal. Shared by the FM tuners and the Codec Zero inputs."""
    player.spectrum.pre_filter = RAW_PCM_GROUP if on else ""
    # Global, because loadfile's options argument differs between the mpv on
    # Bookworm and on Trixie. The cache limits matter: live audio has nothing
    # to seek back into, and with the default donation the back-buffer takes
    # all 50 MiB. Raw PCM arrives in tiny packets that cost about three times
    # their size, which is over 150 MB on a 472 MB board.
    values = (
        {
            "options/demuxer": "rawaudio",
            "options/demuxer-rawaudio-format": fmt,
            "options/demuxer-rawaudio-rate": int(rate),
            "options/demuxer-rawaudio-channels": "stereo",
            "options/demuxer-max-bytes": "2M",
            "options/demuxer-max-back-bytes": "256K",
            "options/demuxer-donate-buffer": "no",
            # A looped link playlist's "inf" is global: the FIFO would be
            # reopened (and block) every time the capture ends.
            "loop-playlist": "no",
        }
        if on
        else {
            "options/demuxer": "",  # the default; "auto" is not a valid value
            "options/demuxer-max-bytes": "50M",
            "options/demuxer-max-back-bytes": "50MiB",
            # mpv_daemon.sh starts mpv with no: "yes" let the back buffer borrow
            # the forward cache and grow far past the rewind budget.
            "options/demuxer-donate-buffer": "no",
            "force-media-title": "",
            # Leaving the tuner ends a sweep's mute, but never "mute all".
            "mute": bool(getattr(player, "muted", False)),
        }
    )
    for name, value in values.items():
        player.mpv.set_property(name, value)


def valid_khz(value: Any) -> int:
    try:
        khz = int(value)
    except (TypeError, ValueError) as exc:
        raise ValueError("frequency must be a whole number of kHz") from exc
    if not FM_MIN_KHZ <= khz <= FM_MAX_KHZ:
        raise ValueError(f"frequency must be between {FM_MIN_KHZ} and {FM_MAX_KHZ} kHz")
    # Both tuners work in 10 kHz units: 93555 would tune 93550 and never match.
    return (khz + 5) // 10 * 10


class RadioService:
    def __init__(self, player, install_dir: Path, state_dir: Path, cfg_get, cfg_set) -> None:
        self.player = player
        self.mpv = player.mpv
        self.install_dir = install_dir
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        self.presets_file = state_dir / "radio_presets.json"
        self.stations_file = state_dir / "radio_stations.json"
        self.mono_file = state_dir / "radio_mono.json"
        self._lock = threading.RLock()  # one tuner call at a time, always
        self._stop_worker = threading.Event()
        self._worker: threading.Thread | None = None
        self.listening = False
        self.frequency_khz = 0
        self.signal: dict[str, int] = {}
        self.rds = RdsDecoder(self._region())
        self._tuned_at = 0.0
        self.not_detected = False
        # Header probe (radio_detect, si4705.probe): True found, False empty,
        # None not asked. Asked at start and on "Check again", only while the
        # option is off. fitted_board says which tuner answered.
        self.fitted: bool | None = None
        self.fitted_board: str | None = None
        self.chip_info: dict = {}
        # The configured tuner did not answer (detect); and the one switched off
        # for that this run (retire_missing), shown in Settings until a reboot.
        self.missing: str | None = None
        self.retired: dict | None = None
        self._tuner = None
        self.last_error = ""
        self.scan: dict[str, Any] = {"running": False, "progress": 0, "found": 0}
        self._chip_up = False
        self._last_pos: float | None = None
        self._pos_moved_at = 0.0
        self._last_retry = 0.0
        self._retries = 0
        self._no_speaker_since = 0.0
        self._resume_pending = False
        self._last_resume_try = 0.0
        # Seek and scan each sweep the band; only one at a time.
        self._sweep = threading.Lock()
        # A scheduled recording has the tuner on this frequency (0: none). The
        # chip then stays up and tuned whoever listens or stops listening.
        self.recording_khz = 0
        self._recordings = 0  # how many share it

    def _region(self) -> str:
        """E: RDS as used in Europe. U: RBDS as used in North America."""
        return "U" if str(self._cfg_get("radio.rds_region") or "E").upper() == "U" else "E"

    def set_region(self, region: str) -> None:
        if region not in ("E", "U"):
            raise ValueError("region must be E (RDS) or U (RBDS)")
        self._cfg_set("radio.rds_region", region)
        self.rds.region = region

    # --- the tuner ---------------------------------------------------------

    @property
    def board(self) -> str:
        """The tuner this box drives. Once the option is on, the one it was
        switched on for (or what config.txt is set up for); before that, the
        one that answered on the header."""
        configured = radio_overlay_board()
        stored = str(self._cfg_get("radio.board") or "")
        if self.enabled() or configured:
            if stored in BOARDS:
                return stored
            return configured or "dabboard"
        return self.fitted_board or (stored if stored in BOARDS else "dabboard")

    @property
    def tuner(self):
        board = self.board
        if self._tuner is None or self._tuner.id != board:
            # Never swapped while the old one may be out of reset.
            if self._tuner is not None and (self._chip_up or self.listening):
                return self._tuner
            self._tuner = make_tuner(board, self._region)
        return self._tuner

    def _shutdown_chip(self) -> None:
        """Into reset. If that can't be confirmed _chip_up stays set, and the worker
        tries again: a chip left out of reset is exposed to a power cut."""
        if self.recording_khz:
            return  # record_close() does it
        try:
            with self._lock:
                if self.tuner.shutdown():
                    self._chip_up = False
        except (OSError, subprocess.SubprocessError):
            pass

    def _boot_and_tune(self, khz: int) -> None:
        # Here and not only behind Listen: the worker boots the chip too.
        if self._undervoltage_now():
            raise MpvError("Power supply is under voltage; not starting the tuner")
        # Set first: a timeout part way through can leave the chip out of reset.
        self._chip_up = True
        try:
            with self._lock:
                self.tuner.boot(khz)
        except TunerNotFound as exc:
            self.not_detected = True
            self._shutdown_chip()
            raise MpvError(str(exc)) from exc
        except (OSError, subprocess.SubprocessError):
            self._shutdown_chip()
            raise
        self.not_detected = False
        self.chip_info = dict(getattr(self.tuner, "rev", {}) or {})

    def _chip_running(self) -> bool:
        with self._lock:
            return self.tuner.running()

    # --- preconditions -----------------------------------------------------

    @staticmethod
    @functools.lru_cache(maxsize=1)
    def board_supported() -> bool:
        """The boards SAFYDO targets; both have the 40-pin header the tuners use.
        Cached: the hardware does not change while the backend runs."""
        forced = os.environ.get("SAFYDO_BOARD")
        if forced:
            return forced in ("pi3aplus", "zero2w")
        try:
            model = Path("/proc/device-tree/model").read_text(errors="replace")
        except OSError:
            return False
        return "Pi 3 Model A Plus" in model or "Pi Zero 2 W" in model

    def detect(self, others: bool = False) -> bool | None:
        """Probe the header for a tuner.

        With nothing set up: the DABBoard first (SPI pins + GPIO 23), then the
        Si4705 (I2C + GPIO 17/27), and the Si4705 only when no DABBoard and
        nothing else (`others`: a HAT EEPROM) is there: its probe pulses GPIO 17.

        With the radio block in config.txt: only the tuner it is set up for,
        through the kernel's own bus, so a board taken off is noticed at the next
        start (`missing` is then set, and GpioBoards.scan switches the option
        off). Never while anything runs the chip."""
        if not self.board_supported():
            return None
        from backend.services import si4705
        from backend.services import radio_detect

        with self._lock:
            if self.listening or self._chip_up or self.scan.get("running"):
                return self.fitted
            configured = radio_overlay_board()
            if configured:
                if self._capture_active():
                    return self.fitted
                if configured == "si4705":
                    found = si4705.probe_configured()
                    if isinstance(found, dict):
                        self.fitted, self.fitted_board, self.chip_info = True, "si4705", found
                else:
                    if self._process_running("radio_cli"):
                        return self.fitted
                    found = radio_detect.probe_configured()
                    if found:
                        self.fitted, self.fitted_board, self.chip_info = True, "dabboard", {}
                if found is False:
                    self.fitted, self.fitted_board, self.chip_info = False, None, {}
                    self.missing = configured
                elif found:
                    self.missing = None
                return self.fitted
            if radio_overlay_configured():
                return self.fitted  # a hand-made overlay line: its pins aren't ours
            dab = radio_detect.probe()
            # `dab is False`, not `not dab`: None means the DABBoard probe could not ask
            # (SPI claimed), and then the header is not ours to drive.
            found_si = si4705.probe() if dab is False and not others else None
            if dab:
                self.fitted, self.fitted_board, self.chip_info = True, "dabboard", {}
            elif isinstance(found_si, dict):
                self.fitted, self.fitted_board, self.chip_info = True, "si4705", found_si
            else:
                # Not fitted only when every probe that ran got to ask.
                asked = [dab] if others else [dab, found_si]
                self.fitted = None if None in asked else False
                self.fitted_board = None
                if self.fitted is False and self.enabled():
                    # Option on but no block (never rebooted into it): nothing there.
                    self.missing = str(self._cfg_get("radio.board") or "") or None
        return self.fitted

    @staticmethod
    def _process_running(name: str) -> bool:
        try:
            return subprocess.run(["pgrep", "-x", name], capture_output=True, timeout=5, check=False).returncode == 0
        except (OSError, subprocess.SubprocessError):
            return True  # can't tell: treat as busy, never probe under it

    def busy(self) -> bool:
        """Something runs the tuner, also one a previous backend started: the
        header probes stand down."""
        return bool(
            self.listening or self._chip_up or self.scan.get("running")
            or (radio_overlay_board() and (self._capture_active() or self._process_running("radio_cli")))
        )

    def header_taken(self, certain: bool) -> None:
        """Another board holds a tuner pin, so no tuner probe may run. `certain`:
        it is a board that covers the header, so a configured tuner is gone."""
        self.fitted, self.fitted_board, self.chip_info = False, None, {}
        if certain and (radio_overlay_board() or self.enabled()):
            self.missing = radio_overlay_board() or str(self._cfg_get("radio.board") or "") or None

    def retire_missing(self) -> str | None:
        """Switch the option off for a tuner that no longer answers, and take its
        block out of config.txt, so the pins are free for something else after
        the next reboot. Returns the tuner switched off, or None."""
        board = self.missing
        if not board:
            return None
        with self._lock:
            if self.listening or self._chip_up:
                return None
            self.set_enabled(False)
            self.missing = None
            self.retired = {"board": board, "label": LABELS.get(board, board), "at": time.time()}
        print(f"radio: {LABELS.get(board, board)} did not answer at start; FM radio switched off", flush=True)
        return board

    def pins_held(self) -> str | None:
        """A tuner whose block is gone but whose overlay this boot still loaded
        (its sound card is there): the pins are free after a reboot."""
        if radio_overlay_board():
            return None
        try:
            cards = Path("/proc/asound/cards").read_text()
        except OSError:
            return None
        for board in BOARDS:
            if f"[{board}" in cards or f" {board} " in cards:
                return board
        return None

    def enabled(self) -> bool:
        return str(self._cfg_get("radio.enabled") or "false").lower() in ("true", "1", "yes")

    def _tools_present(self) -> bool:
        return self.tuner.tools_present()

    def state(self) -> str:
        """Derived on every read, never stored, so it cannot drift from the board."""
        if not self.board_supported():
            return "unsupported"
        if not self.enabled():
            # Off and nothing answered: say so instead of offering the switch.
            # None (couldn't ask) still offers it, as before detection existed.
            return "not_fitted" if self.fitted is False else "disabled"
        if not self._tools_present():
            return "setup_needed"
        if not self.tuner.system_ready():
            return "reboot_required"
        if self.not_detected:
            return "not_detected"
        return "playing" if self.listening else "ready"

    @staticmethod
    def _undervoltage_now() -> bool:
        try:
            out = subprocess.run(
                ["vcgencmd", "get_throttled"], capture_output=True, text=True, errors="replace", timeout=5, check=False
            ).stdout
            return bool(int(out.strip().split("=")[1], 16) & 0x1)
        except (OSError, subprocess.SubprocessError, ValueError, IndexError):
            return False

    def _speaker_ready(self) -> bool:
        """Something can play the tuner: a wired output (Codec Zero, USB card),
        the FM transmitter, or a connected Bluetooth speaker. Checking only the
        last kept FM from resuming on a box with just a wired card, and called
        a frozen capture there "waiting for the speaker" for good."""
        from backend.services.audio_verify import local_output  # noqa: PLC0415
        from backend.services.fmtx import FmTx  # noqa: PLC0415

        try:
            if local_output(self._cfg_get) or FmTx.on():
                return True
        except Exception:  # noqa: BLE001 - fall back to the speaker check
            pass
        try:
            out = subprocess.run(
                ["bluealsa-cli", "list-pcms"], capture_output=True, text=True, errors="replace", timeout=5, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return "a2dpsrc/sink" in out

    # --- capture -----------------------------------------------------------

    @staticmethod
    def _systemctl(*args: str) -> None:
        # Never raises: stopping capture must not get in the way of the chip's reset.
        try:
            subprocess.run(["systemctl", *args], capture_output=True, timeout=20, check=False)
        except (OSError, subprocess.SubprocessError):
            pass

    def _set_mpv_options(self, on: bool) -> None:
        raw_pcm_options(self.player, on, fmt=self.tuner.pcm_format)

    def _start_audio(self) -> None:
        unit = self.tuner.capture_unit
        self._systemctl("reset-failed", unit)
        self._systemctl("start", unit)
        self._set_mpv_options(True)
        self.mpv.load(FIFO, "replace")
        self.mpv.pause(False)
        self._set_title()
        self._last_pos = None
        self._pos_moved_at = time.monotonic()
        self.player.refresh_audio_filters()

    def _stop_audio(self) -> None:
        # The Si4705's digital output goes off before its clocks stop (AN332).
        # A recording keeps them running with a capture of its own.
        try:
            with self._lock:
                if not self.recording_khz:
                    self.tuner.clocks_stopping()
        except (OSError, subprocess.SubprocessError):
            pass
        self._systemctl("stop", self.tuner.capture_unit)

    def _wait_clocks(self) -> None:
        """Until the capture runs, i.e. the Pi drives BCLK/LRCLK. mpv opening the
        FIFO is what lets arecord start, so this follows _start_audio."""
        card = getattr(self.tuner, "card", "")
        status = Path(f"/proc/asound/{card}/pcm0c/sub0/status")
        deadline = time.monotonic() + CLOCKS_TIMEOUT_S
        while time.monotonic() < deadline:
            try:
                if "RUNNING" in status.read_text():
                    time.sleep(0.005)  # board note: clocks >= 1 ms before RST rises
                    return
            except OSError:
                pass
            time.sleep(0.05)
        raise MpvError("The I2S capture did not start, so the tuner has no clock")

    def _set_title(self) -> None:
        try:
            self.mpv.set_property("force-media-title", self.display_name())
        except (MpvError, OSError):
            pass

    def display_name(self) -> str:
        for preset in self.presets():
            if preset.get("frequency_khz") == self.frequency_khz:
                return str(preset.get("name") or "")
        # RDS is whatever the transmitter sends: shown through display().
        return display(self.rds.ps, 64) or f"{self.frequency_khz / 1000:.1f} FM"

    # --- listening ---------------------------------------------------------

    def _remember(self, khz: int) -> None:
        self.frequency_khz = khz
        self.last_error = ""
        self.rds.reset()
        self._tuned_at = time.monotonic()
        self.signal = {}
        self.player._write_state(
            source="radio",
            frequency_khz=khz,
            url=FIFO,
            meta={"name": self.display_name(), "genre": "FM"},
        )
        self._cfg_set("radio.last_frequency_khz", str(khz))
        self._apply_mono()

    # --- mono ---------------------------------------------------------------

    def _mono_set(self) -> set[int]:
        try:
            data = json.loads(self.mono_file.read_text())
        except (OSError, json.JSONDecodeError):
            return set()
        return {x for x in data if isinstance(x, int)} if isinstance(data, list) else set()

    @property
    def mono(self) -> bool:
        """Remembered per frequency: it's the weak stations that need it."""
        return (self.frequency_khz or self._last_khz()) in self._mono_set()

    def set_mono(self, enabled: bool) -> dict:
        khz = self.frequency_khz or self._last_khz()
        chosen = self._mono_set()
        chosen.discard(khz)
        if enabled:
            chosen.add(khz)
        self.mono_file.write_text(json.dumps(sorted(chosen)) + "\n")
        self._apply_mono()
        return self.status()

    def _apply_mono(self) -> None:
        wanted = [MONO_FILTER] if self.listening and self.mono else []
        if self.player.eq.pre_filters != wanted:
            self.player.eq.pre_filters = wanted
            if self.listening:
                self.player.refresh_audio_filters()

    def _last_khz(self) -> int:
        try:
            return valid_khz(self._cfg_get("radio.last_frequency_khz"))
        except ValueError:
            return FM_MIN_KHZ

    def play(self, frequency_khz: int | None = None) -> dict:
        from backend.services.audio_verify import ensure_playback_ready

        khz = valid_khz(frequency_khz) if frequency_khz else self.recording_khz or self._last_khz()
        self._not_while_recording(khz)
        state = self.state()
        if state not in ("ready", "playing", "not_detected"):
            raise ValueError(f"radio is not available: {state}")
        self._resume_pending = False
        with self._lock:
            ensure_playback_ready(self.mpv, self._cfg_get, self.install_dir)
            self.player.enforce_mute()  # a restarted mpv, before anything sounds
            self._not_while_recording(khz)
            self._start_listening(khz)
        return self.status()

    # --- scheduled recordings ----------------------------------------------

    def _not_while_recording(self, khz: int = 0) -> None:
        """There is one tuner: it stays where it is until the recording ends."""
        held = self.recording_khz
        if held and held != khz:
            raise ValueError(f"The tuner is recording {held / 1000:.1f} MHz. Stop the recording to change the frequency")

    def record_open(self, khz: int, start_capture: Callable[[], None]) -> None:
        """Tune for a recording and start its capture. Somebody listening on
        another frequency moves along; nobody listening, nothing is played."""
        khz = valid_khz(khz)
        self._not_while_recording(khz)
        state = self.state()
        if state not in ("ready", "playing", "not_detected"):
            raise ValueError(f"The FM radio is not available: {state}")
        # From here no new seek or scan starts; one that is running is ended.
        with self._lock:
            self._not_while_recording(khz)
            fresh = not self._recordings
            self._recordings += 1
            self.recording_khz = khz
        try:
            if fresh:
                if not self._sweep.acquire(timeout=20):
                    raise MpvError("The tuner is busy searching")
                self._sweep.release()
            with self._lock:
                self._record_tune(khz, start_capture, fresh)
        except Exception:
            self.record_close(lambda: None)
            raise

    def _record_tune(self, khz: int, start_capture: Callable[[], None], fresh: bool) -> None:
        if self._chip_running():
            self._chip_up = True
            # There already: hands off, somebody hears or records it.
            if fresh and not (self.listening and self.frequency_khz == khz):
                self.tuner.tune(khz)
            start_capture()
            if self.tuner.clocks_first:
                self._wait_clocks()
                self.tuner.clocks_started()
        elif self.tuner.clocks_first:
            start_capture()
            self._wait_clocks()
            self._boot_and_tune(khz)
        else:
            self._boot_and_tune(khz)
            start_capture()
        if self.listening and self.frequency_khz != khz:
            self._remember(khz)
            self._set_title()

    def record_close(self, stop_capture: Callable[[], None]) -> None:
        """The recording is over: whoever listens keeps listening, otherwise the
        chip goes back into reset (digital output off, clocks off, reset)."""
        with self._lock:
            self._recordings = max(0, self._recordings - 1)
            if self._recordings:
                stop_capture()
                return
            self.recording_khz = 0
            if self.listening:
                stop_capture()
                return
            try:
                self.tuner.clocks_stopping()
            except (OSError, subprocess.SubprocessError):
                pass
            stop_capture()
            if self._chip_up:
                self._shutdown_chip()

    def _start_listening(self, khz: int) -> None:
        """The ordered start: capture closed, chip running and tuned, capture open.

        A running chip keeps its firmware and is only retuned: uploading firmware
        to it again would stop the I2S clock for no reason.
        """
        self._stop_audio()
        if self.tuner.clocks_first:
            self._start_clocked(khz)
            return
        if self._chip_running():
            if not self.recording_khz:
                self.tuner.tune(khz)
            self._chip_up = True
        else:
            self._boot_and_tune(khz)
        self.listening = True
        self.last_error = ""
        self._remember(khz)
        self._start_audio()

    def _start_clocked(self, khz: int) -> None:
        """The Si4705 order: capture first (the Pi is the I2S clock master), then
        the chip out of reset, POWER_UP, tune, digital output on."""
        self.frequency_khz = khz
        self._start_audio()
        try:
            self._wait_clocks()
            if self._chip_running():
                if not self.recording_khz:
                    self.tuner.tune(khz)
                self.tuner.clocks_started()
                self._chip_up = True
            else:
                self._boot_and_tune(khz)
        except Exception:
            self._stop_audio()
            self._shutdown_chip()
            try:
                self._set_mpv_options(False)
                self.mpv.stop()
            except (MpvError, OSError):
                pass
            raise
        self.listening = True
        self.last_error = ""
        self._remember(khz)
        self._set_title()

    def tune(self, frequency_khz: int) -> dict:
        khz = valid_khz(frequency_khz)
        self._not_while_recording(khz)
        if not self.listening:
            return self.play(khz)
        self._require_chip()
        if self._sweep.locked():
            # The scan's next step (and its final retune) would undo this tune.
            raise ValueError("Scanning — wait for it to finish or stop it first")
        with self._lock:
            # Again under the lock: a Stop in between holds the chip in reset,
            # and tuning it then reopened I2C behind that.
            self._require_chip()
            self._not_while_recording(khz)
            if not self.tuner.tune(khz):
                raise MpvError("Tuner did not accept the frequency")
            self._remember(khz)
            self._set_title()
        return self.status()

    def _require_chip(self) -> None:
        if not self.listening:
            raise ValueError("Start the radio first")
        if not self._chip_up:
            raise ValueError("Waiting for the speaker: the tuner restarts when it returns")

    def _begin_sweep(self, busy: str = "") -> bool:
        """Seek or scan has the tuner to itself, or raises (busy: with this)."""
        self._not_while_recording()
        if not self._sweep.acquire(blocking=False):
            if busy:
                raise ValueError(busy)
            return False
        if self.recording_khz:  # began in between
            self._sweep.release()
            self._not_while_recording()
        return True

    def seek(self, up: bool = True) -> dict:
        """Next or previous station that reads as a valid channel, wrapping once."""
        self._require_chip()
        self._begin_sweep("Already searching")
        if self.tuner.hardware_seek:
            return self._hardware_seek(up)
        step = FM_STEP_KHZ if up else -FM_STEP_KHZ
        span = FM_MAX_KHZ - FM_MIN_KHZ + FM_STEP_KHZ
        start = self.frequency_khz or self._last_khz()
        found = False
        self._mute(True)
        try:
            for n in range(1, span // FM_STEP_KHZ + 1):
                khz = FM_MIN_KHZ + ((start + step * n) - FM_MIN_KHZ) % span
                # Lock per step, and stop as soon as nobody is listening: a sweep of
                # a weak band takes minutes, and Stop must not wait for it.
                with self._lock:
                    if not self.listening or self.recording_khz:
                        break
                    self.tuner.tune(khz)
                    if self._is_station(self.tuner.signal()):
                        self._remember(khz)
                        self._set_title()
                        found = True
                        break
        finally:
            with self._lock:
                if self.listening and not found:
                    self._retune_quietly(start)
            self._mute(False)
            self._sweep.release()
        if found:
            return self.status()
        if not self.listening:
            return self.status()
        raise ValueError("No station found")

    def _hardware_seek(self, up: bool) -> dict:
        """The chip's own seek (Si4705 FM_SEEK_START, wrapping once round the
        band). The lock is taken per poll, so Stop gets in within ~50 ms."""
        start = self.frequency_khz or self._last_khz()
        found = 0
        self._mute(True)
        try:
            with self._lock:
                if not self.listening:
                    return self.status()
                self.tuner.seek_start(up)
            deadline = time.monotonic() + SEEK_TIMEOUT_S
            visited: set[int] = set()
            while True:
                time.sleep(0.05)
                with self._lock:
                    if not self.listening or self.recording_khz or time.monotonic() > deadline:
                        self.tuner.seek_cancel()
                        break
                    result = self.tuner.seek_result()
                    if result is None:
                        continue
                    khz = result["frequency_khz"]
                    # Wrapped all the way round: nothing (else) there.
                    if not result["valid"] or khz == start or khz in visited:
                        break
                    visited.add(khz)
                # The chip judges in one quick look; confirm the way scan does,
                # after the signal settles, and seek on from a false stop.
                time.sleep(SEEK_CONFIRM_S)
                with self._lock:
                    if not self.listening:
                        break
                    if self._is_station(self.tuner.signal()):
                        found = khz
                        break
                    self.tuner.seek_start(up)
            with self._lock:
                if found and self.listening:
                    self._remember(found)
                    self._set_title()
                elif self.listening:
                    self._retune_quietly(start)
        except (OSError, subprocess.SubprocessError):
            with self._lock:
                if self.listening:
                    self._retune_quietly(start)
            raise
        finally:
            self._mute(False)
            self._sweep.release()
        if found or not self.listening:
            return self.status()
        raise ValueError("No station found")

    def _retune_quietly(self, khz: int) -> None:
        try:
            self.tuner.tune(khz)
        except (OSError, subprocess.SubprocessError):
            pass

    @staticmethod
    def _is_station(rsq: dict[str, int]) -> bool:
        return bool(rsq.get("valid")) and rsq.get("snr", 0) >= 6

    def _mute(self, on: bool) -> None:
        # The end of a sweep unmutes only if the user did not mute everything.
        on = on or bool(getattr(self.player, "muted", False))
        try:
            self.mpv.set_property("mute", on)
        except (MpvError, OSError):
            pass

    def stop(self) -> dict:
        self.release()
        try:
            self.mpv.stop()
        except (MpvError, OSError):
            pass
        return self.status()

    def release(self) -> None:
        """Another source is taking over, or Stop: nothing keeps the chip up."""
        # Ahead of the lock: a sweep takes it again after every step, and would win
        # that race for minutes. This way its next step sees the flag and ends.
        was_listening = self.listening
        self.listening = False
        self._resume_pending = False
        with self._lock:
            self._retries = 0
            self.signal = {}
            self.rds.reset()
            self._no_speaker_since = 0.0
            if not was_listening and (self.recording_khz or not self._chip_up):
                return
            try:
                self._stop_audio()
            finally:
                self._shutdown_chip()
            self.player.eq.pre_filters = []
            try:
                self._set_mpv_options(False)
                # Now, not at the next load: a stream that fails its checks would
                # otherwise keep the radio's filters.
                self.player.refresh_audio_filters()
            except (MpvError, OSError):
                pass

    # --- station scan ------------------------------------------------------

    def start_scan(self) -> dict:
        self._require_chip()
        if not self._begin_sweep():
            return self.status()
        self.last_error = ""
        self.scan = {"running": True, "progress": 0, "found": 0}
        threading.Thread(target=self._scan, daemon=True, name="radio-scan").start()
        return self.status()

    def _scan(self) -> None:
        back_to = self.frequency_khz
        found: list[dict] = []
        total = (FM_MAX_KHZ - FM_MIN_KHZ) // FM_STEP_KHZ + 1
        self._mute(True)
        try:
            for n in range(total):
                if not self.listening or not self._chip_up or self.recording_khz:
                    return
                khz = FM_MIN_KHZ + n * FM_STEP_KHZ
                # Lock per step, so a Stop during the scan waits under a second.
                with self._lock:
                    self.tuner.tune(khz)
                    rsq = self.tuner.signal()
                if self._is_station(rsq):
                    found.append(
                        {"frequency_khz": khz, "rssi": rsq.get("rssi", 0), "snr": rsq.get("snr", 0)}
                    )
                self.scan = {"running": True, "progress": round(100 * (n + 1) / total), "found": len(found)}
            if found:
                self.stations_file.write_text(json.dumps(found, indent=2) + "\n")
            else:
                # An unplugged antenna looks just like this. Keep what's there.
                self.last_error = "The scan found no stations; the saved list is unchanged"
        except (OSError, subprocess.SubprocessError) as exc:
            self.last_error = f"Scan failed: {exc}"
        finally:
            with self._lock:
                if self.listening and self._chip_up and back_to:
                    self._retune_quietly(back_to)
            self._mute(False)
            self.scan = {"running": False, "progress": 100, "found": len(found)}
            self._sweep.release()

    def stations(self) -> list[dict]:
        return self._read_list(self.stations_file)

    # --- presets -----------------------------------------------------------

    @staticmethod
    def _read_list(path: Path) -> list[dict]:
        try:
            data = json.loads(path.read_text())
        except (OSError, json.JSONDecodeError):
            return []
        return [x for x in data if isinstance(x, dict)] if isinstance(data, list) else []

    def presets(self) -> list[dict]:
        return self._read_list(self.presets_file)

    def add_preset(self, name: str, frequency_khz: int) -> dict:
        khz = valid_khz(frequency_khz)
        label = name.strip()[:40] or f"{khz / 1000:.1f} FM"
        kept = [p for p in self.presets() if p.get("frequency_khz") != khz]
        kept.append({"name": label, "frequency_khz": khz})
        kept.sort(key=lambda p: p["frequency_khz"])
        self.presets_file.write_text(json.dumps(kept, indent=2) + "\n")
        self._set_title_if_listening()
        return self.status()

    def delete_preset(self, frequency_khz: int) -> dict:
        kept = [p for p in self.presets() if p.get("frequency_khz") != frequency_khz]
        self.presets_file.write_text(json.dumps(kept, indent=2) + "\n")
        self._set_title_if_listening()
        return self.status()

    def _set_title_if_listening(self) -> None:
        if self.listening:
            self._set_title()

    # --- settings ----------------------------------------------------------

    def set_enabled(self, on: bool) -> None:
        """Marks the option on or off and edits config.txt. Takes effect at reboot."""
        if not self.board_supported():
            raise ValueError("The FM radio option needs a Pi Zero 2 W or Pi 3 A+")
        board = self.board
        if not on:
            self._not_while_recording()
            # Stop, not just release, or mpv stays parked on the FIFO. Only when
            # listening, though: this mustn't end an online stream that's playing.
            if self.listening:
                self.stop()
            else:
                self.release()
            self.not_detected = False
        script = self.install_dir / "scripts" / "radio_overlay.sh"
        proc = subprocess.run(
            [str(script), "enable", board] if on else [str(script), "disable"],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=30,
            check=False,
        )
        if proc.returncode != 0:
            raise OSError(proc.stderr.strip() or "could not update config.txt")
        if on:
            self._cfg_set("radio.board", board)
        self._cfg_set("radio.enabled", "true" if on else "false")

    # --- status ------------------------------------------------------------

    def summary(self) -> dict:
        """Cached values only: this runs on the 1 Hz status path."""
        return {
            "state": self.state(),
            "tuner": self.board,
            "tuner_label": LABELS.get(self.board, self.board),
            "multipath_max": self.tuner.multipath_max,
            "listening": self.listening,
            "recording_khz": self.recording_khz or None,
            "frequency_khz": self.frequency_khz or self._last_khz(),
            "name": self.display_name() if self.frequency_khz else "",
            "signal": dict(self.signal),
            "mono": self.mono,
            "radio_text": display(self.rds.rt, 128),
            "rds": self.rds.snapshot() if self.listening else None,
            "error": self.last_error,
        }

    def status(self) -> dict:
        return {
            **self.summary(),
            "presets": self.presets(),
            "stations": self.stations(),
            "scan": dict(self.scan),
            "rds_region": self._region(),
            "band": {"min_khz": FM_MIN_KHZ, "max_khz": FM_MAX_KHZ, "step_khz": FM_STEP_KHZ},
        }

    # --- worker ------------------------------------------------------------

    def start_worker(self) -> None:
        if self._worker is None:
            if not self._adopt_running_session() and self.board_supported() and self.enabled():
                # Nothing is listening, and a chip the last backend left running
                # would otherwise stay out of reset. The worker puts it right.
                self._chip_up = True
            self._worker = threading.Thread(target=self._run, daemon=True, name="radio")
            self._worker.start()
            threading.Thread(target=self._run_rds, daemon=True, name="radio-rds").start()

    def stop_worker(self) -> None:
        self._stop_worker.set()

    def _adopt_running_session(self) -> bool:
        """A backend restart must not interrupt someone listening.

        Only a session that's really playing counts: enabled, capture running and mpv
        on the FIFO. mpv alone stays parked there after capture ended.
        """
        try:
            path = str(self.mpv.get_property_safe("path") or "")
        except (MpvError, OSError):
            return False
        if path != FIFO:
            return False
        if not self.enabled() or not self._capture_active():
            try:
                self.mpv.stop()
            except (MpvError, OSError):
                pass
            return False
        self.listening = True
        self._chip_up = True
        saved = self.player.saved_state().get("frequency_khz")
        self.frequency_khz = saved if isinstance(saved, int) else self._last_khz()
        self._tuned_at = time.monotonic()
        self.player.spectrum.pre_filter = RAW_PCM_GROUP
        self.player.eq.pre_filters = [MONO_FILTER] if self.mono else []
        self._pos_moved_at = time.monotonic()
        # The last backend may have died mid-sweep: muted, on some other frequency.
        self._mute(False)
        if self.tuner.clocks_first and not self.tuner.adopt():
            # Capture running but the chip doesn't answer as powered up: start
            # the session over rather than trust it.
            self._resume_pending = True
            self.listening = False
            try:
                self._stop_audio()
            finally:
                self._shutdown_chip()
            return True
        try:
            with self._lock:
                rsq = self.tuner.signal()
            if rsq.get("frequency_khz") not in (None, self.frequency_khz):
                self._retune_quietly(self.frequency_khz)
        except (OSError, subprocess.SubprocessError):
            pass
        return True

    def _capture_active(self) -> bool:
        try:
            return (
                subprocess.run(
                    ["systemctl", "is-active", "--quiet", self.tuner.capture_unit], timeout=10, check=False
                ).returncode
                == 0
            )
        except (OSError, subprocess.SubprocessError):
            return False

    def resume_after_boot(self) -> None:
        """Off by default: an unattended boot should not expose the chip by itself.

        Only marks the wish. The worker acts on it once the speaker is there, however
        long that takes, the way a saved stream resumes when a speaker reconnects.
        """
        flag = str(self._cfg_get("radio.resume_on_boot") or "false").lower()
        if flag in ("true", "1", "yes") and self.player.saved_state().get("source") == "radio":
            self._resume_pending = True

    def resume_interrupted(self) -> bool:
        """Bring back an FM session that a deploy interrupted.

        Not gated on radio.resume_on_boot: someone was listening a moment
        ago, so this is not an unattended boot exposing the chip. The worker
        plays it once the speaker is ready, the same as the boot path.
        """
        if self.player.saved_state().get("source") != "radio":
            return False
        self._resume_pending = True
        return True

    def _try_resume(self, now: float) -> None:
        if now - self._last_resume_try < RETRY_EVERY_S:
            return
        self._last_resume_try = now
        if self.player.saved_state().get("source") != "radio":
            self._resume_pending = False  # another source was chosen meanwhile
            return
        if self.state() == "ready" and self._speaker_ready():
            try:
                self.play(self.player.saved_state().get("frequency_khz"))
            except (ValueError, TypeError):
                self._resume_pending = False
                raise
            self._resume_pending = False

    def _run(self) -> None:
        while not self._stop_worker.wait(1.0):
            now = time.monotonic()
            try:
                if not self.listening:
                    # The rule the power-cut protection rests on: not listening, no
                    # chip. Anything that left it up gets corrected here.
                    with self._lock:
                        if not self.listening and self._chip_up and not self.recording_khz:
                            self._stop_audio()
                            self._shutdown_chip()
                    if self._resume_pending:
                        self._try_resume(now)
                elif not self.scan["running"]:
                    self._check_playback(now)
            except (MpvError, OSError, ValueError, subprocess.SubprocessError) as exc:
                self.last_error = str(exc)

    def _run_rds(self) -> None:
        """Signal and RDS are read together, the only regular call to the chip."""
        delay = RDS_POLL_FAST_S
        while not self._stop_worker.wait(delay):
            if not self.listening or self._sweep.locked() or not self._chip_up:
                delay = 1.0
                continue
            delay = (
                RDS_POLL_FAST_S
                if time.monotonic() - self._tuned_at < RDS_FAST_FOR_S
                else RDS_POLL_SLOW_S
            )
            try:
                self._poll_rds()
            except (OSError, subprocess.SubprocessError):
                pass

    def _poll_rds(self) -> None:
        with self._lock:
            tuned = self.frequency_khz
            # Under the lock, so a retune can't land between reading and feeding.
            rsq, groups = self.tuner.poll()
            if rsq and rsq.get("frequency_khz") != tuned:
                return
            if rsq:
                self.signal = rsq
            if not groups:
                return
            before = self.rds.ps
            for blocks, errors in groups:
                self.rds.feed(*blocks, errors)
            if self.rds.ps != before and self.listening:
                self._set_title()

    def _check_playback(self, now: float) -> None:
        """Bring the radio back when mpv lost its output or the capture froze.

        Speaker switched off, link dropped, mpv restarted: all of them end with mpv
        idle or its clock stopped and a chip nobody is hearing. The saved source is
        radio, so the generic resume leaves this alone.
        """
        idle = bool(self.mpv.get_property_safe("idle-active", True))
        pos = self.mpv.get_property_safe("time-pos")
        if not idle and pos is not None and pos != self._last_pos:
            self._last_pos = pos
            self._pos_moved_at = now
            self._retries = 0
            self._no_speaker_since = 0.0
            if self.last_error == WAITING_FOR_SPEAKER:
                self.last_error = ""
            return
        if not idle and now - self._pos_moved_at < FROZEN_AFTER_S:
            return
        if not self._speaker_ready():
            if not self._no_speaker_since:
                self._no_speaker_since = now
                self._stop_audio()
            if self._chip_up and now - self._no_speaker_since > NO_SPEAKER_GRACE_S:
                self._shutdown_chip()
            self.last_error = WAITING_FOR_SPEAKER
            return
        self._no_speaker_since = 0.0
        if now - self._last_retry < RETRY_EVERY_S:
            return
        self._last_retry = now
        if self._retries >= RETRY_LIMIT:
            # Giving up means giving up: not a running chip that nobody hears.
            self.stop()
            self.last_error = "Playback stopped and restarting did not help"
            return
        self._retries += 1
        with self._lock:
            # Stop or another source may have got in while this was deciding.
            if self.listening:
                self._start_listening(self.frequency_khz or self._last_khz())
