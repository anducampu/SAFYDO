"""Wired (ethernet) IP settings: DHCP or static, and DNS servers.

One NetworkManager profile, `safydo-ethernet`, owned by the UI. It matches any
USB ethernet adapter (`eth*`, `enx*`) rather than one interface name, because
the boards swap adapters. The USB gadget dev link (`usb0`, Zero 2W) never
matches, so a typo here cannot take the recovery path down with it.

A wrong static address locks the user out of the only control surface, so every
change is on probation: apply() stores what was there before and starts a
transient systemd timer (`safydo-eth-revert`) that puts it back after
REVERT_S seconds unless confirm() is called. The timer lives outside the
backend, so a crashed or restarted backend still reverts. The UI shows the
countdown and a Keep button on whatever address the box answers at.

CLI (used by the timer): python3 -m backend.services.ethernet revert|status
"""

from __future__ import annotations

import ipaddress
import json
import os
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

PROFILE = "safydo-ethernet"
MATCH = "eth* enx*"
PRIORITY = "50"  # above NM's auto "Wired connection N" (0 / -999)
REVERT_S = 120
REVERT_UNIT = "safydo-eth-revert"
STATE_DIR = Path("/var/lib/audio-player")
PENDING = STATE_DIR / "ethernet_pending.json"
INSTALL_DIR = Path(__file__).resolve().parents[2]
_lock = threading.Lock()


def _nmcli(*args: str, timeout: int = 20) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["nmcli", *args], capture_output=True, text=True, errors="replace", timeout=timeout, check=False
    )


def _available() -> bool:
    return bool(shutil.which("nmcli")) and _nmcli("-t", "general", "status", timeout=5).returncode == 0


def _eth_iface() -> str | None:
    """The ethernet adapter in the box now (carrier first), or None."""
    found: list[tuple[int, str]] = []
    try:
        for p in sorted(Path("/sys/class/net").iterdir()):
            n = p.name
            if not (n.startswith("eth") or n.startswith("enx")) or (p / "wireless").is_dir():
                continue
            try:
                carrier = (p / "carrier").read_text().strip() == "1"
            except OSError:
                carrier = False
            found.append((0 if carrier else 1, n))
    except OSError:
        return None
    return min(found)[1] if found else None


def _profile_exists() -> bool:
    r = _nmcli("-t", "-f", "NAME", "con", "show")
    return PROFILE in r.stdout.splitlines()


def _read_profile() -> dict | None:
    """Our profile's settings, or None when it does not exist."""
    if not _profile_exists():
        return None
    r = _nmcli("-t", "-f", "ipv4.method,ipv4.addresses,ipv4.gateway,ipv4.dns,ipv4.ignore-auto-dns", "con", "show", PROFILE)
    kv: dict[str, str] = {}
    for line in r.stdout.splitlines():
        k, _, v = line.partition(":")
        kv[k] = v.replace("\\:", ":").strip()
    method = "static" if kv.get("ipv4.method") == "manual" else "dhcp"
    address = prefix = None
    addrs = [a for a in kv.get("ipv4.addresses", "").split(",") if a.strip()]
    if addrs:
        try:
            iface = ipaddress.IPv4Interface(addrs[0].strip())
            address, prefix = str(iface.ip), iface.network.prefixlen
        except ValueError:
            pass
    dns = [d.strip() for d in kv.get("ipv4.dns", "").split(",") if d.strip() and d.strip() != "--"]
    gw = kv.get("ipv4.gateway", "")
    return {
        "mode": method,
        "address": address,
        "prefix": prefix,
        "gateway": gw if gw and gw != "--" else None,
        "dns": dns,
    }


def _pending() -> dict | None:
    try:
        p = json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return None
    left = int(p.get("deadline", 0) - time.time())
    if left <= -30:
        return None  # the timer has had its turn; stale file
    p["seconds_left"] = max(0, left)
    return p


def status() -> dict:
    if not _available():
        return {"available": False}
    prof = _read_profile()
    return {
        "available": True,
        "iface": _eth_iface(),
        "managed": prof is not None,  # False: NM's automatic DHCP profile is in charge
        "config": prof or {"mode": "dhcp", "address": None, "prefix": None, "gateway": None, "dns": []},
        "pending": _pending(),
        "revert_s": REVERT_S,
    }


def validate(body: dict) -> dict:
    """Normalised settings, or ValueError with a message for the user."""
    mode = str(body.get("mode") or "dhcp").lower()
    if mode not in ("dhcp", "static"):
        raise ValueError("mode must be dhcp or static")
    dns_in = body.get("dns") or []
    if isinstance(dns_in, str):
        dns_in = dns_in.replace(";", ",").replace(" ", ",").split(",")
    dns: list[str] = []
    for d in dns_in:
        d = str(d).strip()
        if not d:
            continue
        try:
            dns.append(str(ipaddress.IPv4Address(d)))
        except ValueError:
            raise ValueError(f"DNS server {d!r} is not an IPv4 address") from None
    if len(dns) > 3:
        raise ValueError("at most 3 DNS servers")
    out = {"mode": mode, "address": None, "prefix": None, "gateway": None, "dns": dns}
    if mode == "dhcp":
        return out
    try:
        prefix = int(body.get("prefix") or 24)
    except (TypeError, ValueError):
        raise ValueError("prefix must be a number (24 = 255.255.255.0)") from None
    if not 8 <= prefix <= 30:
        raise ValueError("prefix must be between 8 and 30")
    try:
        iface = ipaddress.IPv4Interface(f"{str(body.get('address') or '').strip()}/{prefix}")
    except ValueError:
        raise ValueError("IP address is not a valid IPv4 address") from None
    ip, net = iface.ip, iface.network
    if ip in (net.network_address, net.broadcast_address):
        raise ValueError(f"{ip} is the network or broadcast address of {net}")
    if ip.is_loopback or ip.is_multicast or ip.is_link_local or ip.is_unspecified:
        raise ValueError(f"{ip} cannot be used as a host address")
    gw_raw = str(body.get("gateway") or "").strip()
    gw = None
    if gw_raw:
        try:
            gw = ipaddress.IPv4Address(gw_raw)
        except ValueError:
            raise ValueError("gateway is not a valid IPv4 address") from None
        if gw not in net:
            raise ValueError(f"gateway {gw} is not inside {net}")
        if gw == ip:
            raise ValueError("gateway cannot be the box's own address")
    out.update(address=str(ip), prefix=prefix, gateway=str(gw) if gw else None)
    return out


def _nm_args(cfg: dict) -> list[str]:
    if cfg["mode"] == "static":
        args = [
            "ipv4.method", "manual",
            "ipv4.addresses", f"{cfg['address']}/{cfg['prefix']}",
            "ipv4.gateway", cfg["gateway"] or "",
            "ipv4.ignore-auto-dns", "yes",
        ]
    else:
        args = [
            "ipv4.method", "auto",
            "ipv4.addresses", "",
            "ipv4.gateway", "",
            # Own DNS on DHCP: keep the lease, ignore the router's resolvers.
            "ipv4.ignore-auto-dns", "yes" if cfg["dns"] else "no",
        ]
    return args + ["ipv4.dns", ",".join(cfg["dns"])]


def _write_profile(cfg: dict) -> None:
    if _profile_exists():
        r = _nmcli("con", "modify", PROFILE, *_nm_args(cfg))
    else:
        r = _nmcli(
            "con", "add", "type", "ethernet", "con-name", PROFILE, "ifname", "*",
            "connection.autoconnect", "yes", "connection.autoconnect-priority", PRIORITY,
            "match.interface-name", MATCH, *_nm_args(cfg),
        )
    if r.returncode != 0:
        raise RuntimeError((r.stderr or r.stdout or "nmcli failed").strip())


def _activate(iface: str | None, delay: float = 0.0) -> None:
    if delay:
        time.sleep(delay)  # let the HTTP reply leave before the address changes
    if _profile_exists():
        args = ["con", "up", PROFILE] + (["ifname", iface] if iface else [])
    elif iface:
        args = ["dev", "connect", iface]  # NM picks its automatic profile again
    else:
        return
    r = _nmcli(*args, timeout=60)
    if r.returncode != 0:
        print(f"ethernet: activate failed: {(r.stderr or r.stdout).strip()}", flush=True)


def _cancel_timer() -> None:
    for unit in (f"{REVERT_UNIT}.timer", f"{REVERT_UNIT}.service"):
        subprocess.run(["systemctl", "stop", unit], capture_output=True, timeout=10, check=False)
    subprocess.run(["systemctl", "reset-failed", f"{REVERT_UNIT}.service"], capture_output=True, timeout=10, check=False)


def _start_timer() -> None:
    _cancel_timer()
    r = subprocess.run(
        [
            "systemd-run", f"--unit={REVERT_UNIT}", f"--on-active={REVERT_S}", "--timer-property=AccuracySec=1s",
            f"--property=WorkingDirectory={INSTALL_DIR}",
            sys.executable, "-m", "backend.services.ethernet", "revert",
        ],
        capture_output=True, text=True, errors="replace", timeout=15, check=False,
    )
    if r.returncode != 0:
        raise RuntimeError(f"could not arm the safety revert: {(r.stderr or r.stdout).strip()}")


def _save_pending(prev: dict | None, new: dict, iface: str | None) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = PENDING.with_suffix(".tmp")
    with open(tmp, "w") as out:
        out.write(json.dumps({"previous": prev, "new": new, "iface": iface, "deadline": time.time() + REVERT_S}))
        out.flush()
        os.fsync(out.fileno())  # the way back must survive a pulled plug (revert_leftover)
    os.replace(tmp, PENDING)


def apply(body: dict) -> dict:
    cfg = validate(body)
    with _lock:
        if not _available():
            raise RuntimeError("NetworkManager is not running")
        iface = _eth_iface()
        if iface is None:
            raise RuntimeError("no ethernet adapter is plugged in")
        pend = _pending()
        # A change on top of an unconfirmed one keeps the original fallback.
        prev = pend["previous"] if pend else _read_profile()
        _save_pending(prev, cfg, iface)
        _start_timer()
        try:
            _write_profile(cfg)
        except Exception:
            _do_revert()
            raise
    threading.Thread(target=_activate, args=(iface, 1.5), daemon=True, name="eth-apply").start()
    return {
        "ok": True,
        "config": cfg,
        "revert_s": REVERT_S,
        "new_address": cfg["address"],  # None on DHCP: the router picks it
    }


def confirm() -> dict:
    with _lock:
        _cancel_timer()
        had = PENDING.exists()
        PENDING.unlink(missing_ok=True)
    return {"ok": True, "confirmed": had}


def _do_revert() -> dict:
    try:
        pend = json.loads(PENDING.read_text())
    except (OSError, ValueError):
        return {"ok": True, "reverted": False}
    prev, iface = pend.get("previous"), pend.get("iface") or _eth_iface()
    if prev is None:
        _nmcli("con", "delete", PROFILE)  # back to NM's automatic DHCP profile
        if _profile_exists():
            raise RuntimeError("the new wired settings could not be removed")  # kept as pending: tried again
    else:
        _write_profile(prev)
    PENDING.unlink(missing_ok=True)
    _activate(iface)
    print(f"ethernet: settings not confirmed in {REVERT_S} s, reverted to {prev or 'automatic DHCP'}", flush=True)
    return {"ok": True, "reverted": True}


def revert() -> dict:
    with _lock:
        # Run by the timer itself: stopping its own unit would kill this process.
        if os.environ.get("INVOCATION_ID") is None:
            _cancel_timer()
        return _do_revert()


def revert_leftover() -> bool:
    """At the backend's start: a change nobody confirmed, and no timer left to
    undo it. The timer lives in /run, so a restart of the box within the two
    minutes (what one does when a box doesn't answer any more) dropped it, and
    the wrong address stayed for good."""
    if not PENDING.exists():
        return False
    r = subprocess.run(["systemctl", "is-active", "--quiet", f"{REVERT_UNIT}.timer", f"{REVERT_UNIT}.service"],
                       timeout=10, check=False)
    if r.returncode == 0:
        return False  # only the backend restarted: the timer does it, or Keep
    print("ethernet: the box restarted before the new settings were confirmed", flush=True)
    return bool(revert()["reverted"])


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "status"
    if cmd == "revert":
        print(json.dumps(revert()))
    elif cmd == "status":
        print(json.dumps(status(), indent=2))
    else:
        sys.exit(f"usage: {sys.argv[0]} status|revert")
