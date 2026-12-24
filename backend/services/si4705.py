"""Si4705 / Si4706 FM receiver on I2C + I2S: the command layer.

The module (docs/si4705.md) puts a Si4705-D60 on the header: I2C on GPIO 2/3
at address 0x11 (SEN low), RST on GPIO 17 (active low, 100k pull-down on the
board), GPO2/INT on GPIO 27, and I2S on the PCM pins with the Pi as the clock
master. Its 32.768 kHz reference comes from an oscillator on the board (RCLK),
so POWER_UP leaves XOSCEN at 0.

Every byte here is from AN332 "Si47xx Programming Guide" (rev. 207003A, 2024),
section 5 "Commands and Properties for the FM/RDS Receiver"; the section cited
on each item is where its layout is.

Order rules the caller must keep (AN332 Property 0x0104 and §"Digital audio"):
- DCLK and DFS (the I2S capture) must run before DIGITAL_OUTPUT_SAMPLE_RATE is
  set, otherwise the chip stops answering and needs a reset.
- FM_TUNE_FREQ must have been sent after POWER_UP before the sample rate is set.
- The sample rate must go back to 0 before DCLK/DFS stop.
- The board's bring-up note adds: clocks running before RST rises.

No global state, no threads: the caller serialises access (RadioService does
it under its lock). Errors raise Si4705Error, an OSError.
"""

from __future__ import annotations

import fcntl
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path
from typing import Callable, Protocol

ADDRESS = 0x11  # SEN tied low through R7; 0x63 with R8 fitted
I2C_BUS = 1
RST_GPIO = 17
INT_GPIO = 27
SDA_GPIO, SCL_GPIO = 2, 3
PART_NUMBERS = {0x04: "Si4704", 0x05: "Si4705", 0x06: "Si4706"}
RDS_PARTS = (0x05, 0x06)  # the Si4704 has no RDS (AN332 Table 1)

# --- commands (AN332 §5, Table 4) ------------------------------------------
POWER_UP = 0x01
GET_REV = 0x10
POWER_DOWN = 0x11
SET_PROPERTY = 0x12
GET_PROPERTY = 0x13
GET_INT_STATUS = 0x14
FM_TUNE_FREQ = 0x20
FM_SEEK_START = 0x21
FM_TUNE_STATUS = 0x22
FM_RSQ_STATUS = 0x23
FM_RDS_STATUS = 0x24

# Status byte (every response): CTS bit 7, ERR bit 6, RSQINT 3, RDSINT 2, STCINT 0.
CTS = 0x80
ERR = 0x40
STCINT = 0x01

# POWER_UP ARG1: GPO2OEN (bit 6) so INT is driven, FUNC 0 = FM receive.
# ARG2 OPMODE: 0xB0 digital only, 0xB5 analog (LOUT/ROUT) and digital.
PU_ARG1 = 0x40
OPMODE_DIGITAL = 0xB0
OPMODE_BOTH = 0xB5

# --- properties (AN332 §5, Table 5) ----------------------------------------
GPO_IEN = 0x0001
DIGITAL_OUTPUT_FORMAT = 0x0102
DIGITAL_OUTPUT_SAMPLE_RATE = 0x0104
REFCLK_FREQ = 0x0201
REFCLK_PRESCALE = 0x0202
FM_DEEMPHASIS = 0x1100
FM_SEEK_BAND_BOTTOM = 0x1400
FM_SEEK_BAND_TOP = 0x1401
FM_SEEK_FREQ_SPACING = 0x1402
FM_SEEK_TUNE_SNR_THRESHOLD = 0x1403
FM_SEEK_TUNE_RSSI_THRESHOLD = 0x1404
FM_RDS_INT_SOURCE = 0x1500
FM_RDS_INT_FIFO_COUNT = 0x1501
FM_RDS_CONFIG = 0x1502
RX_VOLUME = 0x4000
RX_HARD_MUTE = 0x4001

# DIGITAL_OUTPUT_FORMAT: OFALL bit 7, OMODE bits 6:3 (0000 = I2S), OMONO bit 2,
# OSIZE bits 1:0 (0 = 16, 1 = 20, 2 = 24, 3 = 8 bit).
OSIZE = {16: 0, 20: 1, 24: 2, 8: 3}
# 24-bit I2S, stereo, rising edge: the top 24 bits of the Pi's 32-bit slots.
FORMAT_I2S_24 = 0x0002
SAMPLE_RATE = 48000

# FM_RDS_CONFIG: BLETHA..D (2 bits each, 15:8) then RDSEN bit 0. Thresholds of
# 2 keep only groups whose errors were corrected (AN332: "2,2,2,2 = No group
# stored if any errors are uncorrected"); rds.py then trusts grades 0-1 only.
RDS_CONFIG = 0xAA01
DEEMPHASIS = {"E": 1, "U": 2}  # 01 = 50 us (Europe), 10 = 75 us (USA, the chip default)
SEEK_SNR_DB = 6
FM_MIN_10KHZ = 8750
FM_MAX_10KHZ = 10800

CMD_TIMEOUT_S = 0.3
POWER_UP_TIMEOUT_S = 1.0  # tCTS 110 ms (AN332 Table 31)
STC_TIMEOUT_S = 0.5  # tSTC 60 ms, 80 ms on component 2.0
PROPERTY_SETTLE_S = 0.010  # SET_PROPERTY tCOMP


class Si4705Error(OSError):
    pass


class Bus(Protocol):
    def write(self, data: bytes) -> None: ...

    def read(self, count: int) -> bytes: ...


# --- encoding (pure, unit-tested) -------------------------------------------


def khz_to_units(khz: int) -> int:
    """FM frequencies travel in 10 kHz units: 100.0 MHz is 10000."""
    units = int(khz) // 10
    if not FM_MIN_10KHZ <= units <= FM_MAX_10KHZ:
        raise ValueError(f"{khz} kHz is outside 87.5-108 MHz")
    return units


def cmd_power_up(analog: bool = True) -> bytes:
    """AN332 Command 0x01: ARG1 CTSIEN|GPO2OEN|PATCH|XOSCEN|FUNC, ARG2 OPMODE."""
    return bytes((POWER_UP, PU_ARG1, OPMODE_BOTH if analog else OPMODE_DIGITAL))


def cmd_set_property(prop: int, value: int) -> bytes:
    """AN332 Command 0x12: 0x12 0x00 PROPH PROPL PROPDH PROPDL."""
    return bytes((SET_PROPERTY, 0x00, prop >> 8 & 0xFF, prop & 0xFF, value >> 8 & 0xFF, value & 0xFF))


def cmd_get_property(prop: int) -> bytes:
    """AN332 Command 0x13: 0x13 0x00 PROPH PROPL; reply STATUS, 0, PROPDH, PROPDL."""
    return bytes((GET_PROPERTY, 0x00, prop >> 8 & 0xFF, prop & 0xFF))


def cmd_tune(khz: int) -> bytes:
    """AN332 Command 0x20: ARG1 FREEZE|FAST (0), FREQH, FREQL, ANTCAP 0 = automatic."""
    units = khz_to_units(khz)
    return bytes((FM_TUNE_FREQ, 0x00, units >> 8, units & 0xFF, 0x00))


def cmd_seek(up: bool, wrap: bool = True) -> bytes:
    """AN332 Command 0x21: ARG1 SEEKUP bit 3, WRAP bit 2."""
    return bytes((FM_SEEK_START, (0x08 if up else 0) | (0x04 if wrap else 0)))


def cmd_tune_status(intack: bool = True, cancel: bool = False) -> bytes:
    """AN332 Command 0x22: ARG1 CANCEL bit 1, INTACK bit 0."""
    return bytes((FM_TUNE_STATUS, (0x02 if cancel else 0) | (0x01 if intack else 0)))


def cmd_rds_status(intack: bool = True, flush: bool = False) -> bytes:
    """AN332 Command 0x24: ARG1 STATUSONLY bit 2, MTFIFO bit 1, INTACK bit 0.
    STATUSONLY 0 takes the oldest group out of the FIFO; MTFIFO empties it."""
    return bytes((FM_RDS_STATUS, (0x02 if flush else 0x00) | (0x01 if intack else 0x00)))


def digital_format(bits: int = 24, mono: bool = False, falling: bool = False) -> int:
    """AN332 Property 0x0102, I2S mode (OMODE 0000)."""
    return (0x80 if falling else 0) | (0x04 if mono else 0) | OSIZE[bits]


def parse_rev(resp: bytes) -> dict:
    """AN332 Command 0x10 reply: STATUS PN FWMAJOR FWMINOR PATCHH PATCHL CMPMAJOR
    CMPMINOR CHIPREV (ASCII where noted)."""
    if len(resp) < 9:
        raise Si4705Error("GET_REV reply too short")

    def ascii_(b: int) -> str:
        return chr(b) if 32 <= b < 127 else f"0x{b:02x}"

    return {
        "part_number": resp[1],
        "part": PART_NUMBERS.get(resp[1], f"Si47{resp[1]:02x}"),
        "firmware": ascii_(resp[2]) + "." + ascii_(resp[3]),
        "patch": f"{resp[4]:02x}{resp[5]:02x}",
        "component": ascii_(resp[6]) + "." + ascii_(resp[7]),
        "chip_rev": ascii_(resp[8]),
    }


def parse_tune_status(resp: bytes) -> dict:
    """AN332 Command 0x22 reply: STATUS, BLTF|AFCRL|VALID, READFREQ (2), RSSI,
    SNR, MULT, READANTCAP."""
    if len(resp) < 8:
        raise Si4705Error("FM_TUNE_STATUS reply too short")
    return {
        "band_limit": bool(resp[1] & 0x80),
        "valid": resp[1] & 0x01,
        "frequency_khz": ((resp[2] << 8) | resp[3]) * 10,
        "rssi": resp[4],
        "snr": resp[5],
        "multipath": resp[6],
        "antcap": resp[7],
    }


def parse_rsq(resp: bytes) -> dict:
    """AN332 Command 0x23 reply: STATUS, interrupts, SMUTE|AFCRL|VALID,
    PILOT|STBLEND, RSSI (dBuV), SNR (dB), MULT (0-100), FREQOFF (signed kHz)."""
    if len(resp) < 8:
        raise Si4705Error("FM_RSQ_STATUS reply too short")
    offset = resp[7] - 256 if resp[7] > 127 else resp[7]
    return {
        "valid": resp[2] & 0x01,
        "soft_mute": bool(resp[2] & 0x08),
        "pilot": bool(resp[3] & 0x80),
        "stereo_blend": resp[3] & 0x7F,
        "rssi": resp[4],
        "snr": resp[5],
        "multipath": resp[6],
        "freq_offset_khz": offset,
    }


def parse_rds(resp: bytes) -> dict:
    """AN332 Command 0x24 reply: STATUS, RESP1 flags, RESP2 GRPLOST|RDSSYNC,
    RDSFIFOUSED, BLOCKA..D (2 bytes each, high first), BLE A|B|C|D (2 bits each)."""
    if len(resp) < 13:
        raise Si4705Error("FM_RDS_STATUS reply too short")
    blocks = tuple((resp[4 + 2 * i] << 8) | resp[5 + 2 * i] for i in range(4))
    ble = resp[12]
    errors = (ble >> 6 & 3, ble >> 4 & 3, ble >> 2 & 3, ble & 3)
    return {
        "sync": bool(resp[2] & 0x01),
        "group_lost": bool(resp[2] & 0x04),
        "fifo_used": resp[3],
        "blocks": blocks,
        "errors": errors,
    }


# --- transports ------------------------------------------------------------

I2C_SLAVE = 0x0703  # linux/i2c-dev.h


class I2cDevBus:
    """/dev/i2c-N through i2c-dev. Plain read()/write() give the Si47xx what it
    wants: a write of the command, then separate reads of the reply."""

    def __init__(self, bus: int = I2C_BUS, address: int = ADDRESS) -> None:
        path = f"/dev/i2c-{bus}"
        if not os.path.exists(path):
            subprocess.run(["modprobe", "i2c-dev"], capture_output=True, timeout=10, check=False)
        try:
            self._fd = os.open(path, os.O_RDWR)
        except OSError as exc:
            raise Si4705Error(f"{path}: {exc.strerror or exc}") from exc
        try:
            fcntl.ioctl(self._fd, I2C_SLAVE, address)
        except OSError:
            os.close(self._fd)
            raise

    def write(self, data: bytes) -> None:
        try:
            os.write(self._fd, data)
        except OSError as exc:
            raise Si4705Error(f"I2C write to 0x{ADDRESS:02x} failed: {exc.strerror or exc}") from exc

    def read(self, count: int) -> bytes:
        try:
            return os.read(self._fd, count)
        except OSError as exc:
            raise Si4705Error(f"I2C read from 0x{ADDRESS:02x} failed: {exc.strerror or exc}") from exc

    def close(self) -> None:
        try:
            os.close(self._fd)
        except OSError:
            pass


def i2c_kernel_bus_present(bus: int = I2C_BUS) -> bool:
    """The kernel's I2C driver owns GPIO 2/3 (dtparam=i2c_arm=on)."""
    # /sys/class/i2c-adapter only exists with the old compat class; the bus
    # devices list is there on every kernel.
    return Path(f"/sys/bus/i2c/devices/i2c-{bus}").exists()


# --- reset line -------------------------------------------------------------


def set_reset(high: bool) -> None:
    """Drive RST (GPIO 17). pinctrl on current images, raspi-gpio on older ones.
    config.txt makes it an output held low from boot (gpio=17=op,dl)."""
    tool = shutil.which("pinctrl") or shutil.which("raspi-gpio")
    if not tool:
        raise Si4705Error("neither pinctrl nor raspi-gpio is installed")

    def run(*args: str) -> None:
        proc = subprocess.run(
            [tool, "set", *args], capture_output=True, text=True, errors="replace", timeout=5, check=False
        )
        if proc.returncode != 0:
            raise Si4705Error(f"{Path(tool).name} could not set GPIO {args[0]}: {proc.stderr.strip()}")

    if high:
        # INT (GPO2) must read low as RST rises, or the chip latches the wrong
        # bus mode. config.txt sets this at boot; this doesn't rely on it.
        run(str(INT_GPIO), "ip", "pd")
    run(str(RST_GPIO), "op", "dh" if high else "dl")


# --- the chip ---------------------------------------------------------------


class Si4705:
    def __init__(
        self,
        bus: Bus,
        reset: Callable[[bool], None] = set_reset,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.bus = bus
        self._reset = reset
        self._sleep = sleep
        self._clock = clock
        self.rev: dict = {}

    # Every command: write it, then read the status byte until CTS (AN332 §10,
    # Figure 23). Commands complete at CTS except tune and seek, which complete
    # at STC (Figure 24) and SET_PROPERTY, which completes after tCOMP.
    def command(self, data: bytes, reply: int = 0, timeout: float = CMD_TIMEOUT_S) -> bytes:
        self.bus.write(data)
        deadline = self._clock() + timeout
        while True:
            resp = self.bus.read(1 + reply)
            if resp and resp[0] & CTS:
                break
            if self._clock() > deadline:
                raise Si4705Error(f"Si4705 did not answer command 0x{data[0]:02x} (no CTS)")
            self._sleep(0.002)
        if resp[0] & ERR:
            raise Si4705Error(f"Si4705 refused command 0x{data[0]:02x} (ERR)")
        return resp

    def reset(self) -> None:
        """RST low, then high. The bus mode latches on the rising edge, so INT
        (GPO2, GPIO 27 pulled down) must be low then: it is, while in reset."""
        self._reset(False)
        self._sleep(0.010)
        self._reset(True)
        self._sleep(0.002)

    def hold_reset(self) -> None:
        self._reset(False)

    def power_up(self, analog: bool = True) -> None:
        self.command(cmd_power_up(analog), timeout=POWER_UP_TIMEOUT_S)
        self._sleep(0.110)  # board note: wait ~110 ms after POWER_UP

    def get_rev(self) -> dict:
        self.rev = parse_rev(self.command(bytes((GET_REV,)), reply=8))
        return self.rev

    def power_down(self) -> None:
        self.command(bytes((POWER_DOWN,)))

    def set_property(self, prop: int, value: int) -> None:
        self.command(cmd_set_property(prop, value))
        self._sleep(PROPERTY_SETTLE_S)

    def get_property(self, prop: int) -> int:
        resp = self.command(cmd_get_property(prop), reply=3)
        return (resp[2] << 8) | resp[3]

    def int_status(self) -> int:
        return self.command(bytes((GET_INT_STATUS,)))[0]

    def configure(self, region: str = "E", rds: bool = True) -> None:
        """Everything that doesn't need the I2S clocks, once after POWER_UP."""
        self.set_property(FM_DEEMPHASIS, DEEMPHASIS.get(region, 1))
        self.set_property(FM_SEEK_BAND_BOTTOM, FM_MIN_10KHZ)
        self.set_property(FM_SEEK_BAND_TOP, FM_MAX_10KHZ)  # chip default stops at 107.9
        self.set_property(FM_SEEK_FREQ_SPACING, 10)  # 100 kHz
        # The chip default (3 dB) stops on noise; radio.py calls a station SNR >= 6.
        self.set_property(FM_SEEK_TUNE_SNR_THRESHOLD, SEEK_SNR_DB)
        self.set_property(RX_VOLUME, 63)  # full scale: mpv does the attenuating
        self.set_property(RX_HARD_MUTE, 0)
        self.set_property(DIGITAL_OUTPUT_FORMAT, FORMAT_I2S_24)
        if rds and self.rev.get("part_number") in RDS_PARTS:
            self.set_property(FM_RDS_CONFIG, RDS_CONFIG)

    def set_sample_rate(self, rate: int) -> None:
        """0 turns the digital output off. Only with the I2S clocks running."""
        self.set_property(DIGITAL_OUTPUT_SAMPLE_RATE, rate)

    def _wait_stc(self, timeout: float) -> None:
        deadline = self._clock() + timeout
        while not self.int_status() & STCINT:
            if self._clock() > deadline:
                raise Si4705Error("Si4705 did not finish tuning (no STC)")
            self._sleep(0.010)

    def clear_stc(self) -> None:
        """Ack a leftover STC (a cancelled seek sets it late), so the next
        tune or seek waits for its own."""
        self.tune_status(intack=True)

    def tune(self, khz: int) -> dict:
        self.clear_stc()
        self.command(cmd_tune(khz))
        self._wait_stc(STC_TIMEOUT_S)
        status = self.tune_status()
        self.flush_rds()
        return status

    def flush_rds(self) -> None:
        """Drop RDS groups still queued from the last station or a seek's false
        stops, so PI/PS start clean on the new frequency."""
        if self.rev.get("part_number") in RDS_PARTS:
            self.command(cmd_rds_status(intack=True, flush=True), reply=12)

    def seek_cancel(self, timeout: float = 0.5) -> None:
        """CANCEL, then wait for the STC it raises and ack it."""
        self.tune_status(intack=False, cancel=True)
        deadline = self._clock() + timeout
        while not self.int_status() & STCINT and self._clock() < deadline:
            self._sleep(0.010)
        self.clear_stc()

    def tune_status(self, intack: bool = True, cancel: bool = False) -> dict:
        return parse_tune_status(self.command(cmd_tune_status(intack, cancel), reply=7))

    def seek_start(self, up: bool) -> None:
        self.clear_stc()
        self.command(cmd_seek(up))

    def seek_done(self) -> bool:
        return bool(self.int_status() & STCINT)

    def rsq(self) -> dict:
        return parse_rsq(self.command(bytes((FM_RSQ_STATUS, 0x00)), reply=7))

    def rds_groups(self, limit: int = 25) -> tuple[bool, list[tuple[tuple[int, int, int, int], tuple[int, int, int, int]]]]:
        """Empty the RDS FIFO (25 groups at most, AN332 Command 0x24)."""
        groups = []
        sync = False
        for _ in range(limit):
            status = parse_rds(self.command(cmd_rds_status(), reply=12))
            sync = status["sync"]
            if not status["fifo_used"]:
                break
            groups.append((status["blocks"], status["errors"]))
            if status["fifo_used"] == 1:
                break
        return sync, groups


# --- detection --------------------------------------------------------------


class _BitBangBus:
    """I2C on GPIO 2/3 by hand, for the probe before i2c_arm is on. Open drain:
    a 1 is the line released to the Pi's 1.8k pull-ups, a 0 is driven low."""

    def __init__(self, lgpio, handle, address: int = ADDRESS) -> None:
        self.lg = lgpio
        self.h = handle
        self.address = address
        for pin in (SDA_GPIO, SCL_GPIO):
            lgpio.gpio_claim_input(handle, pin)

    def _set(self, pin: int, level: int) -> None:
        self.lg.gpio_free(self.h, pin)
        if level:
            self.lg.gpio_claim_input(self.h, pin)
        else:
            self.lg.gpio_claim_output(self.h, pin, 0)
        time.sleep(0.00002)

    def _sda(self) -> int:
        return self.lg.gpio_read(self.h, SDA_GPIO)

    def _start(self) -> None:
        self._set(SDA_GPIO, 1)
        self._set(SCL_GPIO, 1)
        self._set(SDA_GPIO, 0)
        self._set(SCL_GPIO, 0)

    def _stop(self) -> None:
        self._set(SDA_GPIO, 0)
        self._set(SCL_GPIO, 1)
        self._set(SDA_GPIO, 1)

    def _byte_out(self, byte: int) -> bool:
        for bit in range(7, -1, -1):
            self._set(SDA_GPIO, byte >> bit & 1)
            self._set(SCL_GPIO, 1)
            self._set(SCL_GPIO, 0)
        self._set(SDA_GPIO, 1)
        self._set(SCL_GPIO, 1)
        ack = self._sda() == 0
        self._set(SCL_GPIO, 0)
        return ack

    def _byte_in(self, last: bool) -> int:
        value = 0
        self._set(SDA_GPIO, 1)
        for _ in range(8):
            self._set(SCL_GPIO, 1)
            value = value << 1 | self._sda()
            self._set(SCL_GPIO, 0)
        self._set(SDA_GPIO, 1 if last else 0)
        self._set(SCL_GPIO, 1)
        self._set(SCL_GPIO, 0)
        self._set(SDA_GPIO, 1)
        return value

    def ack(self) -> bool:
        """Does anything answer the address (a read, so nothing is written)?"""
        self._start()
        try:
            ok = self._byte_out(self.address << 1 | 1)
            if ok:
                self._byte_in(last=True)
            return ok
        finally:
            self._stop()

    def write(self, data: bytes) -> None:
        self._start()
        try:
            if not self._byte_out(self.address << 1):
                raise Si4705Error("no ACK")
            for b in data:
                if not self._byte_out(b):
                    raise Si4705Error("byte not acknowledged")
        finally:
            self._stop()

    def read(self, count: int) -> bytes:
        self._start()
        try:
            if not self._byte_out(self.address << 1 | 1):
                raise Si4705Error("no ACK")
            return bytes(self._byte_in(last=i == count - 1) for i in range(count))
        finally:
            self._stop()

    def release(self) -> None:
        for pin in (SDA_GPIO, SCL_GPIO):
            try:
                self.lg.gpio_free(self.h, pin)
            except Exception:
                pass


def _identify(bus, reset: Callable[[bool], None]) -> dict | None:
    """RST high, POWER_UP analog only (needs no I2S clocks), GET_REV, POWER_DOWN,
    RST low. ~150 ms out of reset. None when nothing Si47xx-like answered."""
    chip = Si4705(bus, reset)
    try:
        chip.reset()
        chip.command(bytes((POWER_UP, 0x00, 0x05)), timeout=POWER_UP_TIMEOUT_S)
        time.sleep(0.110)
        rev = chip.get_rev()
        try:
            chip.power_down()
        except Si4705Error:
            pass
        return rev if rev["part_number"] in PART_NUMBERS else None
    except (Si4705Error, OSError):
        return None
    finally:
        try:
            reset(False)
        except OSError:
            pass


def _pinctrl() -> str | None:
    return shutil.which("pinctrl")


def _pins_are_inputs(pins: tuple[int, ...]) -> bool:
    """True when every pin is an input (the SoC's reset state for 17/27).
    Without pinctrl we cannot tell, so we don't touch them."""
    tool = _pinctrl()
    if not tool:
        return False
    for pin in pins:
        try:
            out = subprocess.run(
                [tool, "get", str(pin)], capture_output=True, text=True, errors="replace", timeout=5, check=False
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        # "17: ip    pd | lo // GPIO17 = input"
        fields = out.split(":", 1)[1].split() if ":" in out else []
        if not fields or fields[0] != "ip":
            return False
    return True


def _release_pins(pins: tuple[int, ...]) -> None:
    """Back to input with pull-down, the SoC's reset state for GPIO 17 and 27.
    The module's own 100k pull-down keeps RST low, so the chip stays in reset."""
    tool = _pinctrl()
    if not tool:
        return
    for pin in pins:
        try:
            subprocess.run([tool, "set", str(pin), "ip", "pd"], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.SubprocessError):
            pass


def probe() -> dict | None | bool:
    """Is a Si4704/05/06 module on the header?

    dict: found (its GET_REV). False: nothing answered. None: couldn't ask.
    The caller makes sure nothing else owns GPIO 2/3/17/27 (no other board found,
    no radio block in config.txt). The pins are left as the SoC's reset state
    has them (input, pull-down), so RST (17) reads low and the chip stays in
    reset. On the kernel-I2C path a pin already set as an output means another
    device owns it: nothing is driven and the answer is None.
    """
    if i2c_kernel_bus_present():
        # I2C may be on for another device, and GPIO 17/27 with it: never drive
        # a pin something has made an output, and put both back as found.
        if not _pins_are_inputs((RST_GPIO, INT_GPIO)):
            return None
        try:
            bus = I2cDevBus()
        except OSError:
            return None
        try:
            # RST is low, so the chip must not answer yet: if something does,
            # it is another device at 0x11, not ours.
            try:
                bus.read(1)
                return False
            except OSError:
                pass
            return _identify(bus, set_reset) or False
        finally:
            bus.close()
            _release_pins((RST_GPIO, INT_GPIO))
    try:
        import lgpio  # type: ignore
    except Exception:
        return None
    from backend.services.leds import _gpiochip_candidates

    for chipno in _gpiochip_candidates():
        try:
            h = lgpio.gpiochip_open(chipno)
        except Exception:
            continue
        bb = None
        try:
            lgpio.gpio_claim_input(h, INT_GPIO, lgpio.SET_PULL_DOWN)
            lgpio.gpio_claim_output(h, RST_GPIO, 0)

            def reset(high: bool, _h=h) -> None:
                lgpio.gpio_write(_h, RST_GPIO, 1 if high else 0)

            bb = _BitBangBus(lgpio, h)
            if bb._sda() == 0 or lgpio.gpio_read(h, SCL_GPIO) == 0:
                return False  # a line held low: not an idle I2C bus
            time.sleep(0.002)
            if bb.ack():
                return False  # something at 0x11 answers with RST low: not ours
            return _identify(bb, reset) or False
        except Exception:
            continue
        finally:
            if bb is not None:
                bb.release()
            try:
                lgpio.gpio_write(h, RST_GPIO, 0)
            except Exception:
                pass
            # Back to inputs at the SoC's reset pull (down for 17 and 27): the
            # board's 100k on RST keeps the chip in reset.
            for pin in (RST_GPIO, INT_GPIO):
                try:
                    lgpio.gpio_free(h, pin)
                    lgpio.gpio_claim_input(h, pin, lgpio.SET_PULL_DOWN)
                    lgpio.gpio_free(h, pin)
                except Exception:
                    pass
            lgpio.gpiochip_close(h)
    return None


def probe_configured(attempts: int = 3) -> dict | None | bool:
    """With the SAFYDO RADIO block live (I2C on, RST an output held low from
    boot): is the module still on the header? Used at start, so a board taken
    off is noticed and its block removed (gpio_boards.GpioBoards.scan).

    The caller makes sure nothing runs the chip (no capture, not listening).
    dict: found. False: nothing answered, every try. None: couldn't ask (the
    block isn't booted with yet, or something else answers at 0x11 in reset).
    A missing module NACKs every transfer; a seated one answers the first try,
    so the retries only cover a one-off glitch before calling it gone.
    """
    if not i2c_kernel_bus_present():
        return None
    try:
        bus = I2cDevBus()
    except OSError:
        return None
    try:
        try:
            set_reset(False)
        except OSError:
            return None
        time.sleep(0.002)
        try:
            bus.read(1)
            return None  # an answer with RST low is not ours: can't tell
        except OSError:
            pass
        for n in range(attempts):
            found = _identify(bus, set_reset)
            if found:
                return found
            if n + 1 < attempts:
                time.sleep(0.3)
        return False
    finally:
        bus.close()
        try:
            set_reset(False)
        except OSError:
            pass


def hold_in_reset() -> None:
    """For the shutdown unit: digital output off and POWER_DOWN if the chip
    answers, then RST low whatever happened."""
    try:
        bus = I2cDevBus()
        try:
            chip = Si4705(bus)
            chip.set_sample_rate(0)
            chip.power_down()
        finally:
            bus.close()
    except OSError:
        pass
    set_reset(False)


if __name__ == "__main__":  # sudo python3 -m backend.services.si4705 probe|off
    what = sys.argv[1] if len(sys.argv) > 1 else "probe"
    if what == "configured":
        result = probe_configured()
        print(result if isinstance(result, dict) else {False: "not found", None: "not checked"}[result])
    elif what == "off":
        hold_in_reset()
        print("Si4705 held in reset")
    else:
        result = probe()
        if isinstance(result, dict):
            print(f"found: {result['part']} firmware {result['firmware']} component {result['component']} rev {result['chip_rev']}")
        else:
            print({False: "not found", None: "not checked"}[result])
