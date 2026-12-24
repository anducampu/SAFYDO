#!/usr/bin/env python3
"""Soak monitor: one line a minute that survives a reboot, for judging stability
experiments on the box (journald is volatile, so a reboot erases the evidence).

  soak_monitor.py run          the service (audio-player-soak.service)
  soak_monitor.py report       per-experiment summary of everything recorded
  soak_monitor.py label NAME   start a new experiment label (written to every line)

Every minute: whether audio flowed, Bluetooth ACL packets, "sag" seconds
(ACL TX under 70 % of the flowing rate: the controller or radio slowing down,
which comes before every underrun), mpv underruns, the AFH channel map (how
many of 79 channels the chip still uses: a direct reading of 2.4 GHz
congestion), memory (available, swap, mpv and backend RSS), load, temperature,
throttling, codec and source, and whether a UI is open.

Events (own lines, the moment they happen): controller hardware error, a
controller reset/rebind (event counters start again), adapter down, and (checked
once a minute) new errors on the BT UART: framing, parity, break, overrun.

Cost: one ioctl a second, two short forks a minute (hcitool afh, vcgencmd), and
about 300 KB a day on the SD card in /var/lib/audio-player/soak/.
"""

from __future__ import annotations

import fcntl
import json
import os
import select
import socket
import struct
import subprocess
import sys
import threading
import time
from pathlib import Path

DIR = Path("/var/lib/audio-player/soak")
LABEL_FILE = DIR / "label"
BT_STATUS = Path("/var/lib/audio-player/bt_status.json")
MPV_SOCK = "/run/audio-player/mpv.sock"
VIZ_LOG = Path("/run/audio-player/viz_left.log")
BT_OFF_MARK = Path("/run/audio-player/bt_off")  # scripts/bt_power.sh

AF_BLUETOOTH, BTPROTO_HCI = 31, 1
HCIGETDEVINFO = 0x800448D3
SOL_HCI, HCI_FILTER = 0, 2
EVT_HW_ERROR = 0x10
_DEV_INFO = struct.Struct("@H8s6sIB8sIIIHHHH10I")

FLOWING_PPS = 50  # ACL TX packets/s above which audio is streaming (SBC-XQ ~105)
SAG = 0.7  # a second below this share of the minute's flowing median is a sag

FIELDS = (
    "ts uptime_s label playing acl_tx sag_s underruns afh_good "
    "mem_avail_mb swap_mb mpv_rss_mb backend_rss_mb load1 temp_c throttled "
    "codec source ui wifi_onboard"
).split()
BASE_FIELDS = 18  # lines written before wifi_onboard existed


def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S")


def _uptime() -> float:
    return float(Path("/proc/uptime").read_text().split()[0])


def _label() -> str:
    try:
        return LABEL_FILE.read_text().strip() or "-"
    except OSError:
        return "-"


def _write(line: str) -> None:
    DIR.mkdir(parents=True, exist_ok=True)
    with open(DIR / f"{time.strftime('%Y-%m-%d')}.tsv", "a") as f:
        f.write(line + "\n")


def _event(kind: str, detail: str = "") -> None:
    _write("\t".join(["EVENT", _now(), f"{_uptime():.0f}", _label(), kind, detail]))
    print(f"soak: {kind} {detail}", flush=True)


UART_INFO = Path("/proc/tty/driver/ttyAMA")
UART_ERR_KEYS = ("fe", "pe", "brk", "oe", "bo")


def uart_errors() -> dict[str, int] | None:
    """Error counters of the BT UART (the PL011 line of /proc/tty/driver/ttyAMA,
    root only). The kernel prints a counter only once it is non-zero, so a
    missing one is 0. None when there is no PL011 to read."""
    try:
        text = UART_INFO.read_text()
    except OSError:
        return None
    for ln in text.splitlines():
        if "PL011" not in ln:
            continue
        out = dict.fromkeys(UART_ERR_KEYS, 0)
        for tok in ln.split():
            k, _, v = tok.partition(":")
            if k in out and v.isdigit():
                out[k] = int(v)
        return out
    return None


def onboard_hci() -> int | None:
    """The adapter in use: the onboard one, else the USB dongle."""
    usb = None
    try:
        for d in Path("/sys/class/bluetooth").iterdir():
            if d.name[:3] == "hci" and d.name[3:].isdigit():
                if "/serial" in os.path.realpath(d / "device"):
                    return int(d.name[3:])
                usb = int(d.name[3:])
    except OSError:
        pass
    return usb


def dev_info(dev: int):
    buf = bytearray(_DEV_INFO.size)
    struct.pack_into("@H", buf, 0, dev)
    try:
        with socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI) as s:
            fcntl.ioctl(s.fileno(), HCIGETDEVINFO, buf)
    except OSError:
        return None
    f = _DEV_INFO.unpack(buf)
    st = f[-10:]
    return f[3] & 1, st[3], st[4]  # up, evt_rx, acl_tx


class Underruns:
    def __init__(self) -> None:
        self.count = 0
        threading.Thread(target=self._run, daemon=True).start()

    def _run(self) -> None:
        while True:
            try:
                with socket.socket(socket.AF_UNIX) as s:
                    s.connect(MPV_SOCK)
                    s.sendall(b'{"command":["request_log_messages","warn"]}\n')
                    buf = b""
                    while chunk := s.recv(65536):
                        buf += chunk
                        *lines, buf = buf.split(b"\n")
                        self.count += sum(1 for ln in lines if b"log-message" in ln and b"underrun" in ln)
            except OSError:
                pass
            time.sleep(3)


class HwErrors:
    """Raw HCI socket filtered to hardware-error events (the kernel copies every
    event to each such socket; this sends nothing)."""

    def __init__(self) -> None:
        self.sock = None
        self.dev = None

    def ensure(self, dev: int | None) -> None:
        if dev == self.dev and self.sock is not None:
            return
        self.close()
        self.dev = dev
        if dev is None:
            return
        s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)
        try:
            s.setsockopt(SOL_HCI, HCI_FILTER, struct.pack("=IIIH2x", 1 << 4, 1 << EVT_HW_ERROR, 0, 0))
            s.bind((dev,))
            s.setblocking(False)
            self.sock = s
        except OSError:
            s.close()

    def close(self) -> None:
        if self.sock is not None:
            self.sock.close()
        self.sock = None

    def wait(self, secs: float) -> int:
        """Sleep up to secs; return the number of hardware-error events seen."""
        n = 0
        end = time.monotonic() + secs
        while (left := end - time.monotonic()) > 0:
            if self.sock is None:
                time.sleep(left)
                break
            try:
                if not select.select([self.sock], [], [], left)[0]:
                    break
                self.sock.recv(64)
                n += 1
            except OSError:
                self.close()
        return n


def _rss_mb(name: str, match: str | None = None) -> float | None:
    for p in Path("/proc").iterdir():
        if not p.name.isdigit():
            continue
        try:
            if (p / "comm").read_text().strip() != name:
                continue
            if match and match not in (p / "cmdline").read_bytes().decode(errors="replace"):
                continue
            for ln in (p / "status").read_text().splitlines():
                if ln.startswith("VmRSS:"):
                    return round(int(ln.split()[1]) / 1024, 1)
        except OSError:
            continue
    return None


def _meminfo() -> tuple[int, int]:
    m = {}
    for ln in Path("/proc/meminfo").read_text().splitlines():
        k, v = ln.split(":", 1)
        m[k] = int(v.split()[0])
    return m["MemAvailable"] // 1024, (m["SwapTotal"] - m["SwapFree"]) // 1024


def _cmd(args: list[str]) -> str:
    try:
        return subprocess.run(args, capture_output=True, text=True, errors="replace", timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _afh_good(mac: str | None) -> str:
    if not mac:
        return ""
    out = _cmd(["hcitool", "afh", mac])
    if "AFH map:" not in out:
        return ""
    hexmap = out.split("AFH map:")[1].strip().removeprefix("0x")
    try:
        return str(min(79, bin(int(hexmap, 16)).count("1")))
    except ValueError:
        return ""


def _wifi_onboard() -> str:
    """off (no onboard WiFi device), blocked, or UNBLOCKED (transmit possible)."""
    state = "off"
    for r in Path("/sys/class/rfkill").glob("rfkill*"):
        try:
            if (r / "type").read_text().strip() != "wlan" or "/usb" in os.path.realpath(r / "device"):
                continue
            state = "blocked" if (r / "soft").read_text().strip() == "1" else "UNBLOCKED"
        except OSError:
            continue
    return state


def _source() -> str:
    try:
        st = json.loads(Path("/var/lib/audio-player/player_state.json").read_text())
    except (OSError, ValueError):
        return ""
    src = str(st.get("kind") or st.get("source") or st.get("type") or "")
    return src[:16]


def run() -> int:
    under = Underruns()
    hw = HwErrors()
    prev = None  # (evt, acl)
    per_sec: list[int] = []
    sags_pending: list[int] = []
    under_seen = under.count
    minute_end = time.monotonic() + 60
    was_up = True
    uart_prev = uart_errors()
    _event("START", f"label={_label()}")
    prev_off = False  # was the last ADAPTER down a user switch-off?
    while True:
        dev = onboard_hci()
        hw.ensure(dev)
        n = hw.wait(1.0)
        if n:
            _event("HW_ERROR", f"events={n}")
        info = dev_info(dev) if dev is not None else None
        # Switched off by the user (bt_power.sh) is not a reset: logged under its
        # own name, which report() does not count.
        switched_off = BT_OFF_MARK.exists()
        if info is None or not info[0]:
            if was_up:
                _event("BT_SWITCHED_OFF" if switched_off else "ADAPTER_DOWN")
            was_up = False
            prev = None
            prev_off = switched_off
        else:
            if not was_up:
                _event("ADAPTER_UP" if prev_off is False else "BT_SWITCHED_ON")
            was_up = True
            _, evt, acl = info
            if prev is not None:
                if evt < prev[0] or acl < prev[1]:
                    _event("CONTROLLER_RESET", "counters restarted (rebind)")
                else:
                    per_sec.append(acl - prev[1])
            prev = (evt, acl)
        if time.monotonic() < minute_end:
            continue
        minute_end += 60
        uart = uart_errors()
        if uart and uart_prev and all(uart[k] >= uart_prev[k] for k in UART_ERR_KEYS):
            new = {k: uart[k] - uart_prev[k] for k in UART_ERR_KEYS if uart[k] > uart_prev[k]}
            if new:
                _event("UART_ERRORS", " ".join(f"{k}=+{v}" for k, v in new.items()))
        uart_prev = uart  # a rebind restarts the counters: just take the new base
        flowing = sorted(x for x in per_sec if x > FLOWING_PPS)
        median = flowing[len(flowing) // 2] if flowing else 0
        playing = len(flowing) >= 30
        sag = sum(1 for x in per_sec if median and x < SAG * median) if playing else 0
        per_sec = []
        uc = under.count
        underruns, under_seen = uc - under_seen, uc
        try:
            bt = json.loads(BT_STATUS.read_text())
        except (OSError, ValueError):
            bt = {}
        mac = bt.get("device_mac") if bt.get("connected") else None
        avail, swap = _meminfo()
        try:
            temp = round(int(Path("/sys/class/thermal/thermal_zone0/temp").read_text()) / 1000, 1)
        except (OSError, ValueError):
            temp = ""
        thr = _cmd(["vcgencmd", "get_throttled"]).strip().removeprefix("throttled=")
        try:
            ui = int(time.time() - VIZ_LOG.stat().st_mtime < 5)
        except OSError:
            ui = 0
        row = [
            _now(), f"{_uptime():.0f}", _label(), int(playing), sum(flowing), sag, underruns,
            _afh_good(mac) if playing else "", avail, swap, _rss_mb("mpv") or "",
            _rss_mb("python3", "uvicorn") or "", os.getloadavg()[0].__round__(2), temp, thr,
            bt.get("codec") or "", _source(), ui, _wifi_onboard(),
        ]
        _write("\t".join(str(x) for x in row))


def label(name: str) -> int:
    DIR.mkdir(parents=True, exist_ok=True)
    LABEL_FILE.write_text(name.strip() + "\n")
    _event("LABEL", name.strip())
    return 0


def report() -> int:
    stats: dict[str, dict] = {}
    for f in sorted(DIR.glob("*.tsv")):
        for ln in f.read_text(errors="replace").splitlines():
            parts = ln.split("\t")
            if parts[0] == "EVENT":
                if len(parts) < 5:
                    continue
                s = stats.setdefault(parts[3], {})
                if parts[4] in ("HW_ERROR", "CONTROLLER_RESET", "ADAPTER_DOWN"):
                    s.setdefault("events", {}).setdefault(parts[4], 0)
                    s["events"][parts[4]] += 1
                    # A reset shows as any of these (a hardware error, the
                    # rebind's counter restart, or the adapter going down for
                    # the WL_ON cycle); clusters within 90 s count once below.
                    s.setdefault("resets_at", []).append(parts[1])
                elif parts[4] == "UART_ERRORS":
                    s["uart_events"] = s.get("uart_events", 0) + 1
                    s.setdefault("uart_at", []).append(parts[1])
                continue
            if len(parts) < BASE_FIELDS:
                continue
            r = dict(zip(FIELDS, parts))
            s = stats.setdefault(r["label"], {})
            s["minutes"] = s.get("minutes", 0) + 1
            s["first"] = s.get("first") or r["ts"]
            s["last"] = r["ts"]
            if r["playing"] == "1":
                s["play_min"] = s.get("play_min", 0) + 1
                s["sag"] = s.get("sag", 0) + int(r["sag_s"])
                s["underruns"] = s.get("underruns", 0) + int(r["underruns"])
                if r["afh_good"]:
                    s.setdefault("afh", []).append(int(r["afh_good"]))
            for k in ("mpv_rss_mb", "backend_rss_mb"):
                if r[k]:
                    s.setdefault(k, []).append(float(r[k]))
            s.setdefault("avail", []).append(int(r["mem_avail_mb"]))
            s.setdefault("swap", []).append(int(r["swap_mb"]))
    for name, s in stats.items():
        hours = s.get("play_min", 0) / 60
        ev = s.get("events", {})
        # One reset shows as a hardware error and/or a rebind a few seconds
        # apart; count clusters within 90 s once.
        resets = 0
        last = None
        for t in sorted(s.get("resets_at", [])):
            ts = time.mktime(time.strptime(t, "%Y-%m-%dT%H:%M:%S"))
            if last is None or ts - last > 90:
                resets += 1
            last = ts
        print(f"== {name}  ({s.get('first', '?')} .. {s.get('last', '?')})")
        print(f"   playing {hours:.1f} h of {s.get('minutes', 0) / 60:.1f} h recorded")
        rate = f"{resets / hours:.2f}/h, one per {60 * hours / resets:.0f} min" if hours and resets else "-"
        print(f"   controller resets: {resets} ({rate})  raw events: {ev}")
        if hours:
            print(f"   underruns {s.get('underruns', 0)} ({s.get('underruns', 0) / hours:.1f}/h)  "
                  f"sag seconds {s.get('sag', 0)} ({s.get('sag', 0) / hours:.0f}/h)")
        if s.get("uart_events"):
            print(f"   BT UART error minutes: {s['uart_events']} (first {s['uart_at'][0]}, last {s['uart_at'][-1]})")
        else:
            print("   BT UART errors: none")
        if s.get("afh"):
            a = s["afh"]
            print(f"   AFH channels in use: min {min(a)} mean {sum(a) / len(a):.0f} max {max(a)} of 79")
        for k, label_ in (("mpv_rss_mb", "mpv RSS"), ("backend_rss_mb", "backend RSS")):
            if s.get(k):
                print(f"   {label_}: {min(s[k]):.0f}..{max(s[k]):.0f} MB (last {s[k][-1]:.0f})")
        if s.get("avail"):
            print(f"   MemAvailable min {min(s['avail'])} MB, swap max {max(s['swap'])} MB")
    return 0


def main(argv: list[str]) -> int:
    if argv[1:2] == ["run"]:
        return run()
    if argv[1:2] == ["report"]:
        return report()
    if argv[1:2] == ["label"] and len(argv) == 3:
        return label(argv[2])
    print(__doc__, file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
