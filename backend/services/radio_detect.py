"""Is a DABBoard on the header? Asked of the chip itself, no overlay or vendor tool.

The board has no HAT EEPROM, and none of its lines carries a pull resistor
(checked on a fitted Zero 2W: INTB, both chip selects and RSTB all follow the
Pi's own pull either way), so the pins can't tell. The Si468x can: release
RSTB, clock one READ_REPLY (0x00) over the SPI0 pins by hand with MISO pulled
up, and put RSTB back low. A fitted chip answers status 0x80 (CTS set), an empty
header reads 0xFF, and so does a fitted chip still held in reset. Takes ~10 ms
with RSTB high, which is the only time the chip is out of reset.

Only ever runs while nothing else owns those pins: never with the radio overlay
configured (radio_cli may have the chip running, and SPI0 is in ALT0 for the
kernel driver), never with /dev/spidev0.0 present, never while the Blinkt
worker holds GPIO 23. A Blinkt on the header instead is harmless: APA102 only
latches on clock edges, and its clock (GPIO 24) is never touched here.
"""

from __future__ import annotations

import ctypes
import fcntl
import os
import shutil
import struct
import subprocess
import time
from pathlib import Path

from backend.services.leds import _gpiochip_candidates, radio_overlay_configured

RSTB, CS, MISO, MOSI, SCLK = 23, 8, 9, 10, 11
CTS = 0x80


def probe_allowed() -> bool:
    return not radio_overlay_configured() and not Path("/dev/spidev0.0").exists()


def probe() -> bool | None:
    """True: a Si468x answered. False: nothing did. None: couldn't ask."""
    if not probe_allowed():
        return None
    try:
        import lgpio  # type: ignore
    except Exception:
        return None
    for chip in _gpiochip_candidates():
        try:
            h = lgpio.gpiochip_open(chip)
        except Exception:
            continue
        try:
            return _ask(lgpio, h)
        except Exception:
            continue  # wrong chip, or a line already claimed
        finally:
            lgpio.gpiochip_close(h)
    return None


def _ask(lgpio, h) -> bool:
    claimed: list[int] = []

    def claim_out(pin: int, level: int) -> None:
        lgpio.gpio_claim_output(h, pin, level)
        claimed.append(pin)

    try:
        claim_out(RSTB, 0)
        claim_out(CS, 1)
        claim_out(SCLK, 0)
        claim_out(MOSI, 0)
        lgpio.gpio_claim_input(h, MISO, lgpio.SET_PULL_UP)
        claimed.append(MISO)

        def status_byte() -> int:
            lgpio.gpio_write(h, CS, 0)
            time.sleep(0.0001)
            value = 0
            for byte in (0x00, 0x00):  # command READ_REPLY, then the status byte
                value = 0
                for bit in range(7, -1, -1):
                    lgpio.gpio_write(h, MOSI, (byte >> bit) & 1)
                    lgpio.gpio_write(h, SCLK, 1)
                    value = (value << 1) | lgpio.gpio_read(h, MISO)
                    lgpio.gpio_write(h, SCLK, 0)
            lgpio.gpio_write(h, CS, 1)
            return value

        if status_byte() != 0xFF:
            return False  # something drives MISO with the chip in reset: not ours
        lgpio.gpio_write(h, RSTB, 1)
        time.sleep(0.005)
        answers = [status_byte() for _ in range(2)]
        return all(a != 0xFF and a & CTS for a in answers)
    finally:
        if RSTB in claimed:
            lgpio.gpio_write(h, RSTB, 0)
        # Hand every line back as an input at the SoC's reset pulls (GPIO 0-8 up,
        # 9-27 down), so RSTB ends low and the chip stays in reset.
        for pin in claimed:
            try:
                lgpio.gpio_free(h, pin)
                pull = lgpio.SET_PULL_UP if pin <= 8 else lgpio.SET_PULL_DOWN
                lgpio.gpio_claim_input(h, pin, pull)
                lgpio.gpio_free(h, pin)
            except Exception:
                pass


# --- with the radio block live ---------------------------------------------
#
# The overlay hands SPI0 to the kernel (/dev/spidev0.0), so the same question
# goes through spidev, with MISO's pull set to up by pinctrl (the function stays
# ALT0) and RSTB raised by pinctrl. Asked only at start and on Scan again, with
# nothing running the chip (radio.RadioService.detect checks).

SPIDEV = "/dev/spidev0.0"
SPI_IOC_WR_MODE = 0x40016B01  # _IOW('k', 1, __u8)
SPI_IOC_MESSAGE_1 = 0x40206B00  # _IOW('k', 0, struct spi_ioc_transfer[1]), 32 bytes
SPI_HZ = 1_000_000


def _pin(*args: str) -> None:
    tool = shutil.which("pinctrl")
    if not tool:
        raise OSError("pinctrl is not installed")
    proc = subprocess.run([tool, "set", *args], capture_output=True, timeout=5, check=False)
    if proc.returncode != 0:
        raise OSError(f"pinctrl set {' '.join(args)} failed")


def _spi_status(fd: int) -> int:
    """READ_REPLY (0x00), then the status byte, in one transfer with CS held."""
    tx = ctypes.create_string_buffer(b"\x00\x00", 2)
    rx = ctypes.create_string_buffer(2)
    xfer = struct.pack(
        "=QQIIHBBBBBB", ctypes.addressof(tx), ctypes.addressof(rx), 2, SPI_HZ, 0, 8, 0, 0, 0, 0, 0
    )
    fcntl.ioctl(fd, SPI_IOC_MESSAGE_1, xfer)
    return rx.raw[1]


def probe_configured(attempts: int = 3) -> bool | None:
    """Is the DABBoard still on the header, with its block in config.txt?
    True found, False nothing answered on every try, None couldn't ask."""
    if not Path(SPIDEV).exists() or not shutil.which("pinctrl"):
        return None
    try:
        fd = os.open(SPIDEV, os.O_RDWR)
    except OSError:
        return None
    found = None
    try:
        fcntl.ioctl(fd, SPI_IOC_WR_MODE, struct.pack("B", 0))
        _pin(str(RSTB), "op", "dl")
        _pin(str(MISO), "pu")
        time.sleep(0.002)
        if _spi_status(fd) != 0xFF:
            return None  # MISO driven with the chip in reset: not something to judge
        found = False
        for n in range(attempts):
            _pin(str(RSTB), "op", "dh")
            time.sleep(0.005)
            answers = [_spi_status(fd) for _ in range(2)]
            _pin(str(RSTB), "op", "dl")
            if all(a != 0xFF and a & CTS for a in answers):
                found = True
                break
            if n + 1 < attempts:
                time.sleep(0.3)
        return found
    except OSError:
        return None
    finally:
        os.close(fd)
        for args in ((str(RSTB), "op", "dl"), (str(MISO), "pd")):
            try:
                _pin(*args)
            except (OSError, subprocess.SubprocessError):
                pass
        if found is False:
            # Nothing there: hand GPIO 23 back as an input at its reset pull.
            try:
                _pin(str(RSTB), "ip", "pd")
            except (OSError, subprocess.SubprocessError):
                pass


if __name__ == "__main__":  # sudo python3 -m backend.services.radio_detect [configured]
    import sys

    result = probe_configured() if sys.argv[1:] == ["configured"] else probe()
    print({True: "found", False: "not found", None: "not checked"}[result])
