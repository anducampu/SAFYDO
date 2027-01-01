"""The FM tuners RadioService can drive, one per board.

RadioService owns everything they share: the panel's state, presets, scan,
mono, the RDS decoder, the FIFO -> mpv path, and the rule that the chip runs
only while someone listens. A tuner is only the chip: boot, tune, read the
signal and RDS, shut down. RadioService serialises every call under its lock.

- DabboardTuner: uGreen DABBoard (Si4688) through the vendor's radio_cli.
  Audio S16_LE; the chip makes its own I2S clocks, so the capture opens after
  the chip is tuned.
- Si4705Tuner: the Si4705/06 module (docs/si4705.md), native over I2C. The Pi
  is the I2S clock master, so the capture (the clocks) must run first, and
  the chip's digital output is switched off before the capture stops.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Callable

from backend.services.leds import radio_overlay_board
from backend.services.si4705 import i2c_kernel_bus_present

RADIO_DIR = Path(os.environ.get("SAFYDO_RADIO_DIR", "/usr/local/lib/ugreen-dab+"))
RADIO_CLI = RADIO_DIR / "radio_cli"
WIRINGPI_LIBS = ("/usr/lib/libwiringPi.so", "/usr/local/lib/libwiringPi.so", "/lib/libwiringPi.so")

LABELS = {"dabboard": "DABBoard FM tuner", "si4705": "Si4705 FM tuner"}

Group = tuple[tuple[int, int, int, int], tuple[int, int, int, int]]


class TunerNotFound(Exception):
    """The chip did not answer when booted."""


def _card_present(name: str) -> bool:
    try:
        return name in Path("/proc/asound/cards").read_text()
    except OSError:
        return False


# --- DABBoard ---------------------------------------------------------------

_FIELDS = {
    "frequency_khz": r"Currently tuned frequency:\s*(-?\d+)",
    "rssi": r"RSSI:\s*(-?\d+)",
    "snr": r"Signal Noise Ratio:\s*(-?\d+)",
    "valid": r"Valid channel:\s*(\d+)",
    "multipath": r"Multipath indicator:\s*(\d+)",
    "rds_sync": r"RDS synchronized:\s*(\d+)",
}
# radio_cli's top level. mpv's slider does the attenuating, and a second gain
# stage in front of the capture would only cost headroom.
CHIP_LEVEL = "63"


def parse_rsq(text: str) -> dict[str, int]:
    out: dict[str, int] = {}
    for key, pattern in _FIELDS.items():
        match = re.search(pattern, text)
        if match:
            out[key] = int(match.group(1))
    return out


def parse_rds_group(text: str) -> Group | None:
    """The raw group and its four error grades from `radio_cli -r`, if one came back."""
    blocks = re.findall(r"^Block ([ABCD])\s+(\d+)\s*$", text, re.M)
    errors = re.findall(r"Bit Errors in Block ([ABCD]):\s*(\d+)", text)
    if len(blocks) != 4 or len(errors) != 4:
        return None
    values = {k: int(v) for k, v in blocks}
    grades = {k: int(v) for k, v in errors}
    return (
        (values["A"], values["B"], values["C"], values["D"]),
        (grades["A"], grades["B"], grades["C"], grades["D"]),
    )


class DabboardTuner:
    id = "dabboard"
    label = LABELS["dabboard"]
    capture_unit = "audio-player-radio-capture.service"
    card = "dabboard"
    shared_pcm = "safydo_fm_dabboard"  # config/alsa/52-safydo-fm.conf
    # S16_LE is the only format the board delivers real audio in.
    pcm_format = "s16le"
    clocks_first = False
    hardware_seek = False
    multipath_max = 255  # Si468x MULT is 0-255 (AN649)
    # The vendor warns a power change while the chip is out of reset can
    # damage it permanently.
    power_cut_risk = True

    def __init__(self, region: Callable[[], str]) -> None:
        self._region = region

    def _cli(self, *args: str, timeout: float = 60.0) -> str:
        proc = subprocess.run(
            [str(RADIO_CLI), *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
            cwd="/tmp",  # -u drops its scan file in the working directory
        )
        return (proc.stdout or "") + (proc.stderr or "")

    @staticmethod
    def tools_present() -> bool:
        return RADIO_CLI.is_file() and any(Path(p).exists() for p in WIRINGPI_LIBS)

    @staticmethod
    def system_ready() -> bool:
        return (
            radio_overlay_board() == "dabboard"
            and _card_present("dabboard")
            and Path("/dev/spidev0.0").exists()
        )

    def boot(self, khz: int) -> None:
        out = self._cli("-b", "F", "-o", "1", "-F", str(khz), "-l", CHIP_LEVEL, "-R", self._region())
        if "Tuned" not in out:
            raise TunerNotFound("The DABBoard did not answer. Check that it is seated on the header")

    def running(self) -> bool:
        try:
            out = self._cli("-r", timeout=15)
        except (OSError, subprocess.SubprocessError):
            return False
        return "not booted" not in out and "Currently tuned frequency" in out

    def tune(self, khz: int) -> bool:
        return "Tuned" in self._cli("-F", str(khz))

    def signal(self) -> dict:
        return parse_rsq(self._cli("-r", timeout=15))

    def poll(self) -> tuple[dict, list[Group]]:
        """Signal and one RDS group share one radio_cli call."""
        text = self._cli("-r", timeout=15)
        group = parse_rds_group(text)
        return parse_rsq(text), [group] if group else []

    def shutdown(self) -> bool:
        """True once the chip is confirmed in reset."""
        if not RADIO_CLI.is_file():
            return True
        try:
            return "shut down" in self._cli("-k", timeout=20)
        except (OSError, subprocess.SubprocessError):
            return False

    def clocks_stopping(self) -> None:
        pass

    def clocks_started(self) -> None:
        pass

    def adopt(self) -> bool:
        return True


# --- Si4705 -----------------------------------------------------------------


class Si4705Tuner:
    id = "si4705"
    label = LABELS["si4705"]
    capture_unit = "audio-player-si4705-capture.service"
    card = "si4705"
    shared_pcm = "safydo_fm_si4705"
    # 24-bit samples in the top of 32-bit I2S slots (DIGITAL_OUTPUT_FORMAT 0x0002).
    pcm_format = "s32le"
    clocks_first = True
    hardware_seek = True
    multipath_max = 100  # AN332 FM_RSQ_STATUS: 0 none, 100 full multipath
    power_cut_risk = False

    def __init__(self, region: Callable[[], str], chip_factory: Callable | None = None) -> None:
        self._region = region
        self._factory = chip_factory or self._open
        self._chip = None
        self._up = False  # out of reset and powered up, as far as we know
        self._digital = False  # DIGITAL_OUTPUT_SAMPLE_RATE is set
        self.rev: dict = {}

    @staticmethod
    def _open():
        from backend.services.si4705 import I2cDevBus, Si4705

        return Si4705(I2cDevBus())

    def _get(self):
        if self._chip is None:
            self._chip = self._factory()
        return self._chip

    def _drop(self) -> None:
        chip, self._chip = self._chip, None
        close = getattr(getattr(chip, "bus", None), "close", None)
        if close:
            close()

    @staticmethod
    def tools_present() -> bool:
        return bool(shutil.which("pinctrl") or shutil.which("raspi-gpio")) and bool(shutil.which("arecord"))

    @classmethod
    def system_ready(cls) -> bool:
        return (
            radio_overlay_board() == "si4705"
            and _card_present(cls.card)
            and i2c_kernel_bus_present()
        )

    def boot(self, khz: int) -> None:
        """With the I2S clocks already running: reset, POWER_UP, check the part,
        set it up, tune, then switch the digital output on."""
        from backend.services.si4705 import SAMPLE_RATE, Si4705Error

        chip = self._get()
        self._up = True  # from the reset on, the chip may be out of reset
        self._digital = False
        try:
            chip.reset()
            chip.power_up(analog=True)
            self.rev = chip.get_rev()
        except Si4705Error as exc:
            self.shutdown()
            raise TunerNotFound(
                "The Si4705 did not answer on I2C 0x11. Check the wiring and that the module gets 5 V"
            ) from exc
        try:
            chip.configure(self._region())
            chip.tune(khz)
            chip.set_sample_rate(SAMPLE_RATE)
            self._digital = True
        except Si4705Error:
            self.shutdown()
            raise

    def adopt(self) -> bool:
        """A new backend finding the capture running and mpv on the FIFO: the
        last one left the chip powered up with its digital output on. Confirmed
        by GET_REV, which only a powered-up chip answers (AN332 Command 0x10)."""
        self._up = True
        self._digital = True
        try:
            self.rev = self._get().get_rev()
            return True
        except OSError:
            return False

    def running(self) -> bool:
        if not self._up:
            return False
        try:
            self._get().tune_status(intack=False)
            return True
        except OSError:
            return False

    def tune(self, khz: int) -> bool:
        try:
            # Compared in the chip's 10 kHz units (valid_khz rounds already).
            return self._get().tune(khz)["frequency_khz"] // 10 == int(khz) // 10
        except OSError:
            return False

    def _signal(self) -> dict:
        chip = self._get()
        tuned = chip.tune_status(intack=False)
        rsq = chip.rsq()
        return {
            "frequency_khz": tuned["frequency_khz"],
            "rssi": rsq["rssi"],
            "snr": rsq["snr"],
            "valid": rsq["valid"],
            "multipath": rsq["multipath"],
            "stereo": rsq["stereo_blend"] if rsq["pilot"] else 0,
        }

    def signal(self) -> dict:
        return self._signal()

    def poll(self) -> tuple[dict, list[Group]]:
        sig = self._signal()
        if self.rev.get("part_number") not in (0x05, 0x06):
            return sig, []
        sync, groups = self._get().rds_groups()
        sig["rds_sync"] = int(sync)
        return sig, groups

    def seek_start(self, up: bool) -> None:
        self._get().seek_start(up)

    def seek_result(self) -> dict | None:
        """None while the seek runs, then its FM_TUNE_STATUS (interrupt cleared)."""
        chip = self._get()
        if not chip.seek_done():
            return None
        status = chip.tune_status(intack=True)
        chip.flush_rds()
        return status

    def seek_cancel(self) -> None:
        # After a Stop, shutdown() has dropped the chip: reopening /dev/i2c-1
        # here would leave a stray handle, and there is no seek left to cancel.
        if self._chip is None or not self._up:
            return
        try:
            self._chip.seek_cancel()
        except OSError:
            pass

    def clocks_stopping(self) -> None:
        """AN332 0x0104: the sample rate must be 0 before DCLK/DFS go away."""
        if self._up and self._digital:
            try:
                self._get().set_sample_rate(0)
            except OSError:
                pass
            self._digital = False

    def clocks_started(self) -> None:
        from backend.services.si4705 import SAMPLE_RATE

        if self._up and not self._digital:
            self._get().set_sample_rate(SAMPLE_RATE)
            self._digital = True

    def shutdown(self) -> bool:
        """Digital output off, POWER_DOWN, RST low. Confirmed by RST being low:
        that holds the chip in reset whatever the I2C side managed."""
        from backend.services.si4705 import set_reset

        if self._chip is not None and self._up:
            try:
                if self._digital:
                    self._chip.set_sample_rate(0)
                self._chip.power_down()
            except OSError:
                pass
        self._digital = False
        try:
            if self._chip is not None:
                self._chip.hold_reset()
            else:
                set_reset(False)
        except OSError:
            return False
        self._up = False
        self._drop()
        return True


def make_tuner(board: str, region: Callable[[], str]):
    return Si4705Tuner(region) if board == "si4705" else DabboardTuner(region)
