"""Notice within seconds that the Bluetooth controller has stopped answering.

On the Pi 3 A+ the BCM4345C0 resets itself now and then while streaming
(2026-11-22: it answers as an unpatched ROM at 115200 baud while the kernel still
talks to it at 2.4 M). Nothing above it is told: hciconfig says UP, BlueZ says
connected, bluealsa says Running. The kernel only complains once somebody sends
an HCI command, which could be 100 s later.

While music plays the controller reports finished packets many times a second.
When those events stop, this sends one cheap command (Read Local Version). A
healthy controller answers in milliseconds, also when the speaker merely walked
out of range or playback was paused. Two unanswered ones mean it is gone: the
reason goes to RUN_DIR/bt_guard.wedge and the watchdog unit, which owns the
recovery, is started.

The counters come from one ioctl a second: no forks, and no HCI traffic while
audio flows. Hardware-error and vendor events are logged as they arrive, because
a firmware crash announces itself and a power dip does not.
"""

from __future__ import annotations

import fcntl
import os
import select
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

RUN_DIR = Path("/run/audio-player")
WEDGE_FILE = RUN_DIR / "bt_guard.wedge"
WATCHDOG_UNIT = "audio-player-bt-watchdog.service"
BT_OFF_MARK = RUN_DIR / "bt_off"  # scripts/bt_power.sh

QUIET_S = 3.0  # events silent this long after a flow: ask the controller
REPROBE_S = 10.0  # while a stalled link stays silent
IDLE_PROBE_S = 30.0  # nothing playing
PROBE_TIMEOUT_S = 2.5
HOLDOFF_S = 45.0  # after a report, leave the watchdog to it

AF_BLUETOOTH = 31
BTPROTO_HCI = 1
HCIGETDEVINFO = 0x800448D3
HCI_FLAG_UP = 1
SOL_HCI, HCI_FILTER = 0, 2
EVT_CMD_COMPLETE, EVT_HW_ERROR, EVT_VENDOR = 0x0E, 0x10, 0xFF
OP_READ_LOCAL_VERSION = 0x1001
# struct hci_dev_info: id, name, bdaddr, flags, type, features, pkt_type,
# link_policy, link_mode, 4 x mtu/pkts, then ten counters.
_DEV_INFO = struct.Struct("@H8s6sIB8sIIIHHHH10I")


def serdev_adapter() -> int | None:
    """hciN of the onboard (UART) controller, never a USB dongle."""
    try:
        for d in Path("/sys/class/bluetooth").iterdir():
            # hciN:M nodes are connections, not adapters.
            if d.name[:3] == "hci" and d.name[3:].isdigit() and "/serial" in os.path.realpath(d / "device"):
                return int(d.name[3:])
    except OSError:
        pass
    return None


def _open(dev: int, events: tuple[int, ...]) -> socket.socket:
    s = socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI)
    try:
        bits = 0
        for e in events:
            bits |= 1 << (e & 63)
        # type_mask (bit 4 = event packets), event_mask[2], opcode (0 = any)
        s.setsockopt(SOL_HCI, HCI_FILTER, struct.pack("=IIIH2x", 1 << 4, bits & 0xFFFFFFFF, bits >> 32, 0))
        s.bind((dev,))
        s.setblocking(False)
    except BaseException:
        s.close()
        raise
    return s


class BtGuard:
    def __init__(self) -> None:
        self._dev: int | None = None
        self._mon: socket.socket | None = None
        self._evt: int | None = None
        self._acl: int | None = None
        self._last_evt = time.monotonic()
        self._flowing = False
        self._next_probe = 0.0
        self._holdoff = 0.0
        self._vendor_logged = 0.0
        self._hw_error_at: float | None = None

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="bt-guard").start()

    def _run(self) -> None:
        while True:
            try:
                self.tick()
            except Exception as exc:  # noqa: BLE001 — never let the guard die
                self._drop()
                print(f"bt-guard: {type(exc).__name__}: {exc}", flush=True)
                time.sleep(5)
            self._wait(1.0)

    # --- one second of watching

    def tick(self) -> None:
        if BT_OFF_MARK.exists():
            # Switched off on purpose: a silent controller is not a wedge.
            self._drop()
            self._dev = None
            return
        now = time.monotonic()
        dev = serdev_adapter()
        if dev != self._dev:
            self._drop()
            self._dev = dev
        if dev is None:
            return
        info = self._info(dev)
        if info is None or not info[0] & HCI_FLAG_UP:
            # Switched off or mid-recovery, unless it just reported a hardware
            # error: then the kernel's reset failed (it needs up to ~4 s to try)
            # and the controller is gone.
            hw = self._hw_error_at
            if hw is not None and now - hw > 5 and now >= self._holdoff:
                self._hw_error_at = None
                self._report("hardware error, and the adapter is down")
            self._reset(now)
            return
        if self._mon is None:
            self._mon = _open(dev, (EVT_HW_ERROR, EVT_VENDOR))
        _, evt, acl = info
        if self._hw_error_at is not None and now - self._hw_error_at > 20:
            self._hw_error_at = None  # recovered by itself
        if evt != self._evt:
            self._flowing = self._acl is not None and acl - self._acl > 10
            self._evt, self._acl, self._last_evt = evt, acl, now
            self._next_probe = now + (QUIET_S if self._flowing else IDLE_PROBE_S)
            if self._hw_error_at is not None:
                # The hardware-error burst itself moves the event counter (20+
                # events on 2026-11-24 20:40:29). Counted as activity, it pushed
                # the probe out to IDLE_PROBE_S and the watchdog timer found the
                # reset 38 s later. Probe once the kernel's own reset has had
                # its few seconds.
                self._next_probe = min(self._next_probe, self._hw_error_at + QUIET_S)
            return
        if now < self._next_probe or now < self._holdoff:
            return
        quiet = now - self._last_evt
        if self._probe_twice(dev):
            # Answered, so the silence is a pause or a speaker out of reach.
            self._next_probe = time.monotonic() + (REPROBE_S if self._flowing else IDLE_PROBE_S)
            return
        info = self._info(dev)
        if info is None or not info[0] & HCI_FLAG_UP:
            return  # went down under us: not for us to judge
        self._report(f"no answer to 2 HCI commands, no event for {quiet + 2 * PROBE_TIMEOUT_S:.0f}s")

    def controller_ok(self) -> bool:
        """For xq_probe: does the controller answer right now? Unknown is yes."""
        dev = serdev_adapter()
        if dev is None:
            return True
        info = self._info(dev)
        if info is None or not info[0] & HCI_FLAG_UP:
            return False
        try:
            return self._probe_twice(dev)
        except OSError:
            return True

    # --- helpers

    def _reset(self, now: float) -> None:
        self._evt = self._acl = None
        self._flowing = False
        self._last_evt = now
        self._next_probe = now + QUIET_S

    def _drop(self) -> None:
        if self._mon is not None:
            self._mon.close()
            self._mon = None
        self._reset(time.monotonic())

    @staticmethod
    def _info(dev: int) -> tuple[int, int, int] | None:
        buf = bytearray(_DEV_INFO.size)
        struct.pack_into("@H", buf, 0, dev)
        try:
            with socket.socket(AF_BLUETOOTH, socket.SOCK_RAW, BTPROTO_HCI) as s:
                fcntl.ioctl(s.fileno(), HCIGETDEVINFO, buf)
        except OSError:
            return None
        f = _DEV_INFO.unpack(buf)
        stats = f[-10:]  # err_rx err_tx cmd_tx evt_rx acl_tx ...
        return f[3], stats[3], stats[4]

    def _probe_twice(self, dev: int) -> bool:
        return self._probe(dev) or self._probe(dev)

    @staticmethod
    def _probe(dev: int) -> bool:
        with _open(dev, (EVT_CMD_COMPLETE,)) as s:
            s.send(struct.pack("<BHB", 1, OP_READ_LOCAL_VERSION, 0))
            end = time.monotonic() + PROBE_TIMEOUT_S
            while (left := end - time.monotonic()) > 0:
                if not select.select([s], [], [], left)[0]:
                    return False
                pkt = s.recv(300)
                # type, event, length, ncmd, opcode
                if len(pkt) >= 6 and pkt[1] == EVT_CMD_COMPLETE and struct.unpack_from("<H", pkt, 4)[0] == OP_READ_LOCAL_VERSION:
                    return True
            return False

    def _wait(self, secs: float) -> None:
        """Sleep, but log hardware-error and vendor events, and probe after the former."""
        end = time.monotonic() + secs
        while (left := end - time.monotonic()) > 0:
            if self._mon is None:
                time.sleep(left)
                return
            try:
                if not select.select([self._mon], [], [], left)[0]:
                    return
                pkt = self._mon.recv(300)
            except OSError:
                self._drop()
                return
            now = time.monotonic()
            if len(pkt) >= 2 and pkt[1] == EVT_HW_ERROR:
                print(f"bt-guard: hardware error event {pkt[1:].hex()}", flush=True)
                self._hw_error_at = now
                self._next_probe = min(self._next_probe, now)
            elif now - self._vendor_logged > 1.0:
                self._vendor_logged = now
                print(f"bt-guard: vendor event {pkt[1:65].hex()}", flush=True)

    def _report(self, reason: str) -> None:
        self._holdoff = time.monotonic() + HOLDOFF_S
        print(f"bt-guard: controller not answering ({reason}) — starting the recovery", flush=True)
        try:
            RUN_DIR.mkdir(parents=True, exist_ok=True)
            tmp = WEDGE_FILE.with_suffix(".tmp")
            tmp.write_text(f"{int(float(Path('/proc/uptime').read_text().split()[0]))} {reason}\n")
            os.replace(tmp, WEDGE_FILE)
        except OSError as exc:
            print(f"bt-guard: {exc}", flush=True)
            return
        subprocess.run(
            ["systemctl", "start", "--no-block", WATCHDOG_UNIT],
            capture_output=True, text=True, errors="replace", timeout=15, check=False,
        )
