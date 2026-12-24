#!/usr/bin/env bash
# Shared constants and helpers for player scripts
set -euo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/rpi-audio-player}"
CONFIG_DIR="${CONFIG_DIR:-${INSTALL_DIR}/config}"
STATE_DIR="${STATE_DIR:-/var/lib/audio-player}"
RUN_DIR="${RUN_DIR:-/run/audio-player}"
PLAYER_CONFIG="${PLAYER_CONFIG:-${CONFIG_DIR}/player.yaml}"
BT_STATUS_FILE="${BT_STATUS_FILE:-${STATE_DIR}/bt_status.json}"
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
YAML_EDIT="${YAML_EDIT:-${SCRIPT_DIR}/_yaml_edit.py}"

# Board/OS detection (platform_board, platform_os, board_* predicates).
# `if` rather than `[[ ]] &&`: a false test as the last command would abort the
# sourcing script under `set -e`.
if [[ -r "${SCRIPT_DIR}/platform.sh" ]]; then
    # shellcheck source=scripts/platform.sh
    source "${SCRIPT_DIR}/platform.sh"
fi

log()  { echo "[$(basename "$0")] $*" >&2; }
warn() { echo "[$(basename "$0")] WARNING: $*" >&2; }
die()  { echo "[$(basename "$0")] ERROR: $*" >&2; exit 1; }

require_cmd() {
    local cmd
    for cmd in "$@"; do
        command -v "$cmd" >/dev/null 2>&1 || die "missing command: ${cmd}"
    done
}

# Path to the active boot config.txt (Bookworm: /boot/firmware; legacy: /boot).
# Echoes the path, or nothing if neither exists (caller decides how to handle).
boot_config_path() {
    if [[ -f /boot/firmware/config.txt ]]; then
        echo /boot/firmware/config.txt
    elif [[ -f /boot/config.txt ]]; then
        echo /boot/config.txt
    fi
}

# First USB-attached uplink interface that is actually usable (carrier + IPv4).
# Matched by device path, not name: a USB ethernet dongle shows up as eth0 on a
# board with no built-in NIC, while WiFi dongles get MAC-derived wlx* names.
# The gadget dev link (usb0) is excluded — it is a PC tether, not an uplink.
# Echoes the interface name, or nothing. Never fails the caller.
usb_uplink_iface() {
    local path iface devpath
    for path in /sys/class/net/*; do
        iface="$(basename "$path")"
        [[ "$iface" == "lo" || "$iface" == usb* ]] && continue
        devpath="$(readlink -f "${path}/device" 2>/dev/null || true)"
        [[ "$devpath" == *"/usb"* ]] || continue
        [[ "$(cat "${path}/carrier" 2>/dev/null || echo 0)" == "1" ]] || continue
        if ip -4 -o addr show "$iface" 2>/dev/null | grep -q "inet "; then
            echo "$iface"
            return 0
        fi
    done
    return 0
}

# True when apt has an installable candidate for the package.
#
# `apt-get install` is all-or-nothing: a single name it cannot resolve makes it
# reject the whole list. Availability is not uniform across suite and arch —
# Debian ships libfdk-aac-dev in non-free, Raspbian trixie armhf does not — so
# optional packages have to be probed, never assumed.
apt_pkg_available() {
    apt-cache policy "$1" 2>/dev/null | awk '/Candidate:/{print $2}' | grep -qv '^(none)$'
}

# The onboard WiFi interface, if the radio is still live. Onboard chips hang off
# SDIO/mmc, dongles off USB — so the device path, not the name, is what tells
# them apart (a dongle can be called wlan0 too once the onboard radio is gone).
# Echoes nothing when onboard WiFi is already disabled or absent.
onboard_wlan_iface() {
    local wpath iface devpath
    for wpath in /sys/class/net/*/wireless; do
        [[ -e "$wpath" ]] || continue
        iface="$(basename "$(dirname "$wpath")")"
        devpath="$(readlink -f "/sys/class/net/${iface}/device" 2>/dev/null || true)"
        [[ "$devpath" == *"/usb"* ]] && continue
        echo "$iface"
        return 0
    done
    return 0
}

# Interface carrying the current default route — i.e. the link this SSH session
# most likely arrived on. Used as a lockout guard before touching a radio.
default_route_iface() {
    ip -4 route show default 2>/dev/null | awk '/ dev /{for(i=1;i<NF;i++) if($i=="dev"){print $(i+1); exit}}'
}

cfg_get() {
    python3 "$YAML_EDIT" --config "$PLAYER_CONFIG" get "$1"
}

cfg_set() {
    python3 "$YAML_EDIT" --config "$PLAYER_CONFIG" set "$1" "$2"
}

normalize_mac() {
    local mac="$1"
    mac="${mac^^}"
    mac="${mac//-/:}"
    if [[ "$mac" =~ ^([0-9A-F]{2}:){5}[0-9A-F]{2}$ ]]; then
        echo "$mac"
        return 0
    fi
    return 1
}

primary_mac() {
    cfg_get "bluetooth.primary_mac" 2>/dev/null || true
}

# Bluetooth switched off by the user (Settings / BT panel, scripts/bt_power.sh).
# bluetooth.enabled in player.yaml survives a reboot; the /run marker is what
# the 1 Hz Python watchers read without forking. Either one means off.
BT_OFF_MARK="${RUN_DIR}/bt_off"
bt_switched_off() {
    [[ -f "$BT_OFF_MARK" ]] && return 0
    [[ "$(cfg_get bluetooth.enabled 2>/dev/null)" =~ ^([Ff]alse|0|no|off)$ ]]
}

bt_ensure_ready() {
    require_cmd bluetoothctl
    ! bt_switched_off || die "Bluetooth is switched off (turn it on in the web UI)"
    bluetoothctl show >/dev/null 2>&1 || die "bluetooth adapter unavailable"
    bluetoothctl power on >/dev/null 2>&1 || true
    # Bondable (mgmt flag, exposed as the adapter's Pairable property) MUST be
    # on when we pair OUT to a speaker, or BlueZ completes the pairing without
    # storing a long-term key: `Paired: yes, Bonded: no`, which evaporates on
    # the next disconnect/restart (no dir under /var/lib/bluetooth). Some boots
    # come up non-bondable, so re-assert it on every BT op.
    bluetoothctl pairable on >/dev/null 2>&1 || true
    bluetoothctl agent NoInputNoOutput >/dev/null 2>&1 || true
    bluetoothctl default-agent >/dev/null 2>&1 || true
}

# One org.bluez.Device1 property, read straight off D-Bus ("b true",
# 's "JBL Go 3"'; empty when the device is unknown). These checks run in
# polling loops, and every bluetoothctl launch registers an agent client and an
# advertisement monitor with bluetoothd: ~1 launch/s with no speaker connected
# (mpv_daemon.sh waiting) is the churn that once stole the pairing agent.
#
# Every adapter, not just hci0: with a USB dongle fitted — the documented
# workaround for the onboard controller — the speaker can live under hci1, and
# a hardcoded hci0 read it as unknown, i.e. never paired and never connected.
# A "true" from any adapter wins (a speaker merely *seen* in a scan on hci0 is
# still paired and connected on hci1); otherwise the first answer. One call on
# a single-adapter box, as before.
bt_dev_prop() {
    local mac="${1^^}" prop="$2" d hci out first=""
    if command -v busctl >/dev/null 2>&1; then
        for d in /sys/class/bluetooth/hci*; do
            hci="${d##*/}"
            [[ "$hci" =~ ^hci[0-9]+$ ]] || continue   # hciN:M = an ACL link
            out="$(busctl get-property org.bluez "/org/bluez/${hci}/dev_${mac//:/_}" \
                org.bluez.Device1 "$prop" 2>/dev/null)" || continue
            [[ "$out" == "b true" ]] && { printf '%s\n' "$out"; return 0; }
            [[ -n "$first" ]] || first="$out"
        done
        [[ -z "$first" ]] || printf '%s\n' "$first"
        return 0
    fi
    # No busctl: same answer, the expensive way.
    bluetoothctl info "$mac" 2>/dev/null | awk -v k="$prop" -F': ' '
        $1 ~ "^[[:space:]]*" k "$" { v = $2; if (v == "yes") print "b true";
            else if (v == "no") print "b false"; else print "s \"" v "\""; exit }'
}

bt_device_connected() { [[ "$(bt_dev_prop "$1" Connected)" == "b true" ]]; }
bt_device_paired() { [[ "$(bt_dev_prop "$1" Paired)" == "b true" ]]; }
# Paired but not bonded = the link key lives only in bluetoothd's memory, so
# restarting bluetooth.service forgets the pairing.
bt_device_bonded() { [[ "$(bt_dev_prop "$1" Bonded)" == "b true" ]]; }

bt_device_name() {
    local v
    v="$(bt_dev_prop "$1" Alias)"
    [[ -n "$v" ]] || v="$(bt_dev_prop "$1" Name)"
    v="${v#s \"}"
    echo "${v%\"}"
}

# Does the device answer a page at all? A speaker that is off, asleep, or held by
# a phone fails here in ~5 s; the connect loop used to spend 3 attempts and 90 s
# finding that out, and the UI got a timeout. Two pings: one missed page
# (radio busy streaming to another device) must not condemn a speaker.
bt_device_reachable() {
    local mac="$1"
    command -v l2ping >/dev/null 2>&1 || return 0  # can't tell: let connect try
    timeout 7 l2ping -c 1 -t 5 "$mac" >/dev/null 2>&1 && return 0
    timeout 7 l2ping -c 1 -t 5 "$mac" >/dev/null 2>&1
}

# Every wireless interface present, whatever it is called. Onboard radios are
# wlan0, but USB dongles often enumerate as wlx<mac> under predictable naming —
# hardcoding wlan0 is why the captive portal never worked on a dongle.
wireless_ifaces() {
    local p iface
    for p in /sys/class/net/*/wireless; do
        [[ -d "$p" ]] || continue
        iface="$(basename "$(dirname "$p")")"
        [[ -n "$iface" ]] || continue
        # Silent mode: the onboard radio is not ours to use, for WiFi or an AP.
        if onboard_wifi_silent \
            && [[ "$(readlink -f "/sys/class/net/${iface}/device" 2>/dev/null)" != *"/usb"* ]]; then
            continue
        fi
        echo "$iface"
    done
}

# Onboard WiFi "silent" mode (wifi_onboard.sh silent): the WiFi driver loads, so
# the combo chip gets its firmware and Cypress's coexistence settings
# (btc_mode/btc_params in brcmfmac43455-sdio.txt), but the radio stays
# rfkill-blocked, NetworkManager ignores it and nothing picks it for WiFi or the
# setup AP. A stability experiment for the BT chip resets (2026-11-24): with
# dtoverlay=disable-wifi the WiFi half is powered (WL_ON) but never set up.
ONBOARD_WIFI_SILENT_MARK="${STATE_DIR}/onboard_wifi_silent"
onboard_wifi_silent() { [[ -f "$ONBOARD_WIFI_SILENT_MARK" ]]; }

# Keep the onboard radio silent. Run after anything that unblocks all WiFi
# (rfkill unblock wifi, nmcli radio wifi on) and after a dongle comes or goes.
#
# NetworkManager folds every wlan rfkill switch into ONE state: a soft block on
# the onboard radio reads as "WiFi disabled" for the USB dongle too (measured
# 2026-12-21 on the 3 A+: block the onboard switch and wlan1 goes unavailable
# within a second). So the block is only possible while no USB WiFi adapter is
# present. With one, the onboard radio stays silent by the other layers: NM
# leaves it unmanaged (driver:brcmfmac), wireless_ifaces() skips it, and its
# interface is held down, so nothing scans or transmits on it.
onboard_wifi_resilence() {
    onboard_wifi_silent || return 0
    local r usb_wifi=0 want
    for r in /sys/class/rfkill/rfkill*; do
        [[ "$(cat "$r/type" 2>/dev/null)" == "wlan" ]] || continue
        [[ "$(readlink -f "$r/device" 2>/dev/null)" == *"/usb"* ]] && usb_wifi=1
    done
    want=$(( usb_wifi ? 0 : 1 ))
    for r in /sys/class/rfkill/rfkill*; do
        [[ "$(cat "$r/type" 2>/dev/null)" == "wlan" ]] || continue
        [[ "$(readlink -f "$r/device" 2>/dev/null)" == *"/usb"* ]] && continue
        echo "$want" > "$r/soft" 2>/dev/null || true
    done
    local p iface
    for p in /sys/class/net/*/wireless; do
        [[ -d "$p" ]] || continue
        iface="$(basename "$(dirname "$p")")"
        [[ "$(readlink -f "/sys/class/net/${iface}/device" 2>/dev/null)" == *"/usb"* ]] && continue
        ip link set "$iface" down 2>/dev/null || true
    done
}

first_wireless_iface() { wireless_ifaces | head -1; }

# Every IPv4 default gateway, one "<gw> <iface>" per line.
default_gateways() {
    ip -4 route show default 2>/dev/null | awk '
        { gw=""; dev="" }
        { for (i = 1; i < NF; i++) {
              if ($i == "via") gw = $(i+1)
              if ($i == "dev") dev = $(i+1)
          }
          if (gw != "" && dev != "") print gw, dev }'
}

# True when this gateway answers — ICMP first, ARP second.
#
# The ARP fallback is not belt-and-braces: some gateways drop echo requests, and
# a neighbour entry with a hardware address proves frames are crossing the link,
# which is all "is this uplink alive" really asks. The ping is what populates it,
# so the order matters. A wedged adapter fails both: no reply, and the entry goes
# FAILED or INCOMPLETE.
gateway_answers() {
    local gw="$1" dev="$2" neigh
    ping -c1 -W1 -n -q -I "$dev" "$gw" >/dev/null 2>&1 && return 0
    neigh="$(ip -4 neigh show "$gw" dev "$dev" 2>/dev/null)"
    [[ "$neigh" == *lladdr* ]] || return 1
    [[ "$neigh" == *FAILED* || "$neigh" == *INCOMPLETE* ]] && return 1
    return 0
}

# True when this box actually has a way off the network.
#
# This used to mean "some interface has carrier and an IPv4 address", which is a
# statement about configuration, not connectivity. During an eight-minute outage
# the USB dongle kept carrier, its address and the default route while passing no
# traffic at all (a port wedged with error -71 does exactly this), so the captive
# watcher saw a healthy uplink the whole time and never raised the setup AP.
#
# So: ask the default gateway. The gateway and not the internet — a WAN outage is
# not this box's problem to solve, and raising an AP over it would take the UI off
# the LAN for no reason. No default route at all is likewise no uplink; that is
# the state a freshly plugged, never-configured adapter sits in.
#
# UPLINK_PROBE=0 restores the old configuration-only test, for a link where
# neither ICMP nor ARP can work (a point-to-point modem, say).
have_uplink() {
    local gw dev
    if [[ "${UPLINK_PROBE:-1}" == "0" ]]; then
        [[ -n "$(default_route_iface)" ]] && return 0
        return 1
    fi
    while read -r gw dev; do
        [[ -n "$gw" && -n "$dev" ]] || continue
        gateway_answers "$gw" "$dev" && return 0
    done < <(default_gateways)
    return 1
}

# True while a user-initiated pair/connect/scan is in flight. Anything that
# would page, suspend or tear down the radio must stand down for it — a wedge
# watchdog unbinding the driver mid-pair is indistinguishable, to the user, from
# the pairing simply failing. Moved here from bt_autoconnect.sh so the watchdog
# reuses the tested implementation rather than growing a second one.
bt_ops_busy() {
    local pairing="${RUN_DIR}/pairing.active" lock="${RUN_DIR}/btctl.lock"
    local scan="${RUN_DIR}/scan.active" sentinel
    # The scan sentinel holds a deadline epoch and expires by itself, so a
    # killed scan cannot wedge this permanently. reconnect.active is the
    # backend cycling a speaker's link itself (bluetooth.py `reconnecting`).
    for sentinel in "$scan" "${RUN_DIR}/reconnect.active"; do
        if [[ -e "$sentinel" ]]; then
            local deadline now
            deadline="$(cat "$sentinel" 2>/dev/null || echo 0)"
            now="$(date +%s)"
            if [[ "$deadline" =~ ^[0-9]+$ ]] && (( now < deadline )); then
                return 0
            fi
        fi
    done
    if [[ -e "$pairing" ]]; then
        local age
        age=$(( $(date +%s) - $(stat -c %Y "$pairing" 2>/dev/null || echo 0) ))
        (( age < 120 )) && return 0
    fi
    [[ -e "$lock" ]] || return 1
    exec 8>"$lock"
    if ! flock -n 8; then
        exec 8>&-
        return 0
    fi
    flock -u 8
    exec 8>&-
    return 1
}

# The hciN that belongs to the on-board serdev UART controller, if any. Never
# assume hci0: add a USB Bluetooth dongle — the documented workaround for boards
# whose onboard controller misbehaves — and the numbering is whatever order the
# two enumerated in. Recovering the wrong adapter is worse than recovering none.
bt_serdev_hci() {
    local d dev
    for d in /sys/class/bluetooth/hci*; do
        # /sys/class/bluetooth also holds ACL *connection* nodes named hciN:M,
        # whose device path runs through the adapter and therefore matches the
        # same serial pattern. Adapters only.
        [[ "$(basename "$d")" =~ ^hci[0-9]+$ ]] || continue
        [[ -e "${d}/device" ]] || continue
        dev="$(readlink -f "${d}/device" 2>/dev/null || true)"
        [[ "$dev" == *"/serial"*"-"* ]] || continue
        basename "$d"
        return 0
    done
    return 1
}

# The hciN of a USB dongle, if its driver is loaded (scripts/bt_adapter.sh).
bt_usb_hci() {
    local d
    for d in /sys/class/bluetooth/hci*; do
        [[ "$(basename "$d")" =~ ^hci[0-9]+$ && -e "${d}/device" ]] || continue
        [[ "$(readlink -f "${d}/device")" == */usb* ]] || continue
        basename "$d"
        return 0
    done
    return 1
}

BT_SERDEV_DRIVER="${DRIVER_DIR:-/sys/bus/serial/drivers/hci_uart_bcm}"

# Closing the UART waits up to 30 s for the bytes still queued to go out, and a
# hung chip holds CTS so they never do (13:45:10-13:45:41 on 2026-12-23). With the
# pin switched to a plain input the UART reads CTS as granted, the queue drains
# into the dead chip and the close returns. Measured on the Zero 2W: at once.
BT_CTS_PIN=30
bt_cts_release() {
    command -v pinctrl >/dev/null 2>&1 || return 1
    [[ "$(pinctrl get "$BT_CTS_PIN" 2>/dev/null)" == *"= CTS0"* ]] || return 1
    pinctrl set "$BT_CTS_PIN" ip
}
# The kernel does not set the pin up again at the rebind: the UART kept it.
bt_cts_restore() { pinctrl set "$BT_CTS_PIN" a3 pu 2>/dev/null || warn "could not restore the CTS pin"; }

bt_unbind_serdev() {
    local dev="$1" pid i released=false rc=0
    ( echo "$dev" > "${BT_SERDEV_DRIVER}/unbind" ) 2>/dev/null &
    pid=$!
    for ((i = 0; i < 400; i++)); do
        kill -0 "$pid" 2>/dev/null || break
        if (( i == 10 )) && bt_cts_release; then
            released=true
            log "the chip holds the line, letting the unsent data go"
        fi
        sleep 0.1
    done
    wait "$pid" || rc=$?
    $released && bt_cts_restore
    return "$rc"
}

# --- Bluetooth adapter state ------------------------------------------------
#
# One reader for "is this controller up", because the two callers have opposite
# polarity — bt_recover.sh retries when it is not up, bt_watchdog.sh escalates —
# and a second copy is exactly how they came to disagree about the cases where
# the answer is not knowable.
#
# Prints one of:
#   up       the adapter exists and is UP
#   down     the adapter exists and is not UP
#   absent   there is no such adapter
#   unknown  hciconfig could not be asked. NOT the same as down: hciconfig is
#            deprecated and may simply be gone. Anything destructive must treat
#            this as "do nothing", or a missing tool reads as a wedged radio.
bt_hci_state() {
    local hci="${1:-}" out
    [[ -n "$hci" && -e "/sys/class/bluetooth/${hci}" ]] || { echo absent; return 0; }
    command -v hciconfig >/dev/null 2>&1 || { echo unknown; return 0; }
    out="$(hciconfig "$hci" 2>/dev/null || true)"
    [[ -n "$out" ]] || { echo unknown; return 0; }
    if grep -qE '^[[:space:]]*UP' <<<"$out"; then echo up; else echo down; fi
}

# No `exit` in the awk: quitting early kills the producer with SIGPIPE, and
# under `set -o pipefail` that fails the assignment this usually feeds — which
# errexit then turns into a silent abort of the caller. The input is a handful
# of lines; read all of it and keep the first match.
bt_hci_bdaddr() {
    hciconfig "${1:?}" 2>/dev/null \
        | awk '/BD Address/ && !seen {print $3; seen = 1}' || true
}

# All-zero BD address means the firmware patch never loaded — the chip is there
# as far as the driver is concerned, and dead as far as anything else is.
bt_hci_initialised() {
    local a
    a="$(bt_hci_bdaddr "${1:?}" || true)"
    [[ -n "$a" && "$a" != "00:00:00:00:00:00" ]]
}

# The expander line that really powers the Pi 3 A+'s BT/WiFi chip, as a VideoCore
# mailbox GPIO number, or nothing (return 1) where cycling it is not known safe.
#
# On this board BT_ON does not reset the chip: with WL_ON high, holding BT_ON low
# for 10 s left a hung chip hung. WL_ON low cuts it (the chip's CTS goes high at
# once) and Bluetooth does not run without it. Unbind, WL_ON low, WL_ON high,
# rebind brought the controller back in ~3 s from healthy, from hung and from
# dead (2026-11-22). Refused when the onboard WiFi is in use or something holds
# the line: the same line powers the WiFi.
# The platform device of the MMC host that carries the onboard WiFi's SDIO
# function, as "<driver dir> <device name>", for unbinding it around a WL_ON
# cycle in silent mode. Refuses (returns 1) unless it is certain the host
# carries nothing else: no block device under it, and not the root disk's host.
onboard_sdio_host() {
    local d real host drv root_dev root_real
    for d in /sys/bus/sdio/devices/*; do
        [[ -e "$d" ]] || continue
        real="$(readlink -f "$d")"
        [[ "$real" == */mmc_host/* ]] || return 1
        host="${real%%/mmc_host/*}"
        [[ -L "$host/driver" ]] || return 1
        compgen -G "$host/mmc_host/*/*/block" >/dev/null && return 1
        root_dev="$(findmnt -no SOURCE / 2>/dev/null || true)"
        root_dev="${root_dev#/dev/}"
        root_real="$(readlink -f "/sys/class/block/${root_dev}" 2>/dev/null || true)"
        [[ -n "$root_real" && "$root_real" == "$host"/* ]] && return 1
        drv="$(readlink -f "$host/driver")"
        echo "$drv $(basename "$host")"
        return 0
    done
    return 1
}

bt_wl_on_gpio() {
    local line off d silent_host=false
    [[ "$(platform_board 2>/dev/null || echo other)" == "pi3aplus" ]] || return 1
    command -v vcmailbox >/dev/null 2>&1 || return 1
    # An SDIO function on the bus means the onboard WiFi is live. In silent mode
    # (driver loaded, radio unused) bt_recover.sh unbinds its MMC host first,
    # which also releases WL_ON from the host's power sequencer.
    for d in /sys/bus/sdio/devices/*; do
        [[ -e "$d" ]] || continue
        onboard_wifi_silent && onboard_sdio_host >/dev/null || return 1
        silent_host=true
        break
    done
    line="$(gpioinfo 2>/dev/null | awk '/"WL_ON"/ && !seen {print; seen = 1}' || true)"
    [[ -n "$line" ]] || return 1
    # consumer="x" is libgpiod 2; libgpiod 1 prints unused, or the consumer.
    # In silent mode the consumer is the WiFi power sequencer, released above.
    if ! $silent_host; then
        [[ "$line" == *consumer=* || "$line" == *"[used]"* ]] && return 1
    fi
    off="$(sed -nE 's/^[[:space:]]*line[[:space:]]+([0-9]+):.*/\1/p' <<<"$line")"
    [[ "$off" =~ ^[0-9]+$ ]] || return 1
    echo $(( 128 + off ))   # the expander starts at 128 in the firmware's numbering
}

# SET_GPIO_STATE / GET_GPIO_STATE mailbox tags.
vc_gpio_set() { vcmailbox 0x00038041 8 8 "${1:?}" "${2:?}" >/dev/null 2>&1; }
vc_gpio_get() {
    local w
    w="$(vcmailbox 0x00030041 8 8 "${1:?}" 0 2>/dev/null | awk '{print $7}')"
    [[ "$w" =~ ^0x[0-9a-fA-F]+$ ]] && echo $(( w )) || return 1
}

# Whether unbinding the driver can actually power-cycle the BT chip.
#
# Pi 3 A+ with its onboard WiFi off: yes, because bt_recover.sh cycles WL_ON
# between the unbind and the rebind (see bt_wl_on_gpio). The rest of this note
# is about unbinding alone.
#
# Unbinding releases the BT_ON line and drives it low. That resets the chip only
# where BT_ON is a real SoC GPIO (Zero 2W: pinctrl-bcm2835). Where it sits on the
# VideoCore-managed expander (Pi 3 A+/4: raspberrypi-exp-gpio) the line moves and
# the chip does not, so the rebind fails at the vendor baudrate command and
# leaves the adapter dead — from a *healthy* starting state just as readily as
# from a wedged one. Verified on both boards 2026-08-08.
#
# Prints yes | no | unknown, and `unknown` is the important one: every caller is
# destructive, so "cannot tell" must never be spelled "yes". Probes, in order of
# how much they actually prove:
#   1. the label of the GPIO chip that carries BT_ON — needs libgpiod's
#      gpioinfo, which install.sh installs (gpiod) for exactly this
#   2. the expander existing at all: it is only present on the boards that put
#      BT_ON behind it, so finding one is a sound "no"
#   3. the board model, for the two boards this project is verified on
bt_rebind_verdict() {
    local chip label d
    bt_wl_on_gpio >/dev/null && { echo yes; return 0; }
    # Same SIGPIPE trap as bt_hci_bdaddr, and this one bit on real hardware:
    # awk exiting at the match killed gpioinfo mid-write, pipefail returned 141,
    # and errexit abandoned the function — so a Zero 2W, where the rebind is the
    # recovery that works, answered nothing at all and was treated as "unknown".
    chip="$(gpioinfo 2>/dev/null | awk '/^gpiochip/{c=$1} /BT_ON/ && !seen {print c; seen = 1}' || true)"
    if [[ -n "$chip" ]]; then
        # Only /sys/bus/gpio/devices is keyed by chip *name*. The legacy
        # /sys/class/gpio tree names its directories after the GPIO base (512+
        # under dynamic allocation), so "gpiochip0" never appears there and
        # looking for it was a no-op.
        d="/sys/bus/gpio/devices/${chip}/label"
        if [[ -e "$d" ]]; then
            label="$(cat "$d" 2>/dev/null || true)"
            [[ "$label" == *exp-gpio* ]] && { echo no; return 0; }
            [[ -n "$label" ]] && { echo yes; return 0; }
        fi
    fi
    for d in /sys/bus/gpio/devices/*/label /sys/class/gpio/gpiochip*/label; do
        [[ -e "$d" ]] || continue
        grep -q "exp-gpio" "$d" 2>/dev/null && { echo no; return 0; }
    done
    case "$(platform_board 2>/dev/null || echo other)" in
        zero2w)   echo yes ;;   # BT_ON on pinctrl-bcm2835, rebind verified
        pi3aplus) echo no ;;    # BT_ON on the expander: fatal without the WL_ON cycle
        *)        echo unknown ;;
    esac
}

# True only when a rebind is *known* to work. "Cannot tell" is a refusal, not a
# green light — the rebind kills a healthy controller wherever it does not apply.
bt_rebind_viable() { [[ "$(bt_rebind_verdict)" == "yes" ]]; }

# Printable form, for install.sh — it shells out through common_query and only
# ever sees stdout, never an exit status.
bt_rebind_viable_str() { bt_rebind_verdict; }

MPV_UNIT="${MPV_UNIT:-audio-player-mpv.service}"

mpv_socket_ready() { [[ -S "${RUN_DIR}/mpv.sock" ]]; }

# mpv_daemon.sh exits when no BT sink is up at startup, and systemd only retries
# on a ~2 min cycle — so the IPC socket is routinely missing long after a device
# actually connected, and every playback call 503s meanwhile. Note `try-restart`
# is a no-op on a failed/inactive unit, i.e. in exactly the case that needs the
# repair, so these always use plain `restart`.
# --no-block is required, not cosmetic: mpv.service is ordered
# After=audio-player-bt-autoconnect.service, so a blocking restart issued from
# inside that unit would wait on a job systemd cannot run until it exits.
mpv_restart_now() {
    command -v systemctl >/dev/null 2>&1 || return 0
    log "restarting ${MPV_UNIT}${1:+ (${1})}"
    systemctl restart --no-block "$MPV_UNIT" >/dev/null 2>&1 || true
}

# Start mpv only when it is actually down — a live socket is left alone so this
# never interrupts playback that is already running.
mpv_ensure_running() {
    mpv_socket_ready && return 0
    # Still starting (mpv_daemon.sh probes the outputs and waits for the
    # speaker's PCM before mpv opens its socket: up to ~30 s on the Zero 2W).
    # A restart now killed the start in progress, and a second caller then
    # killed the next one. Give a fresh start 60 s before calling it missing.
    if command -v systemctl >/dev/null 2>&1 && systemctl is-active --quiet "$MPV_UNIT"; then
        local since now
        since="$(systemctl show -p ActiveEnterTimestampMonotonic --value "$MPV_UNIT" 2>/dev/null)"
        now="$(awk '{printf "%d", $1 * 1000000}' /proc/uptime)"
        if [[ "$since" =~ ^[0-9]+$ ]] && (( since > 0 && now - since < 60000000 )); then
            return 0
        fi
    fi
    mpv_restart_now "${1:-IPC socket missing}"
}

# ALSA device string for mpv/aplay: bluealsa:DEV=MAC,PROFILE=a2dp
# FM transmitter switched on (backend/services/fmtx.py). mpv_daemon.sh then
# feeds it: through the ALSA tap next to the speaker, or alone into its FIFO.
# Codec Zero (DA7213, docs/codec-zero.md): its ALSA card id, found by the codec.
codec_zero_card() {
    local info
    for info in /proc/asound/card*/pcm0p/info; do
        [[ -r "$info" ]] || continue
        if grep -q da7213 "$info" 2>/dev/null; then
            cat "${info%/pcm0p/info}/id"
            return 0
        fi
    done
    return 1
}
# Wired outputs that are switched on and present: the Codec Zero, a USB sound card
# (docs/usb-audio.md). The rules are the backend's own, backend/services/wired.py:
#   wired_outputs sinks     the cards, one ALSA name a line; fails without any
#   wired_outputs prepare   the same for codec_tap.py, and prints mpv's device
wired_outputs() {
    (cd "$INSTALL_DIR" && python3 -m backend.services.wired "$1")
}

# Bluetooth speaker and wired outputs together (outputs.together, default on).
# Needs cmt's LADSPA delay line (safydo_multi opens it even at 0 s): without it
# the wired outputs play alone, as before.
MULTI_LADSPA="/usr/lib/ladspa/cmt.so"
outputs_together() {
    [[ -r "$MULTI_LADSPA" ]] || return 1
    [[ ! "$(cfg_get outputs.together 2>/dev/null)" =~ ^([Ff]alse|0|no|off)$ ]]
}
# The Bluetooth speaker with a copy for the wired cards (config/alsa/51-safydo-multi.conf),
# the speaker held back by outputs.bt_delay_ms (0..500). Written exactly as
# backend/services/outputs.py writes it (bt_delay_arg): the backend compares names.
multi_mpv_audio_device() {
    local mac="$1" ms
    ms="$(cfg_get outputs.bt_delay_ms 2>/dev/null || true)"
    [[ "$ms" =~ ^[0-9]+$ ]] || ms=0
    (( ms > 500 )) && ms=500
    printf 'alsa/safydo_multi:DEV=%s,BTDELAY=%d.%03d\n' "$mac" $((ms / 1000)) $((ms % 1000))
}
# The wired copies' delays for scripts/codec_tap.py, in ms (0..2000; 0 = as soon
# as the relay can): an HDMI screen has its own.
write_codec_tap_target() {
    local ms pair
    for pair in "wired_delay_ms target" "hdmi_delay_ms hdmi_target"; do
        ms="$(cfg_get "outputs.${pair% *}" 2>/dev/null || true)"
        [[ "$ms" =~ ^[0-9]+$ ]] || ms=0
        (( ms > 2000 )) && ms=2000
        echo "$ms" > "${RUN_DIR}/codec_tap.${pair#* }"
    done
}

FMTX_ON_MARK="${RUN_DIR}/fmtx_on"
fmtx_on() {
    [[ -f "$FMTX_ON_MARK" ]] && [[ -x /usr/local/bin/txengine ]]
}
fmtx_mpv_audio_device() {
    local mac="$1"
    echo "alsa/safydo_fmtx:DEV=${mac}"
}
bt_mpv_audio_device() {
    local mac="$1"
    echo "alsa/bluealsa:DEV=${mac},PROFILE=a2dp"
}

bt_bluealsa_pcm() {
    local mac="$1"
    echo "bluealsa:DEV=${mac},PROFILE=a2dp"
}

write_bt_status() {
    local json="$1"
    mkdir -p "$STATE_DIR"
    # tmp + rename: a power cut mid-write must leave the old status, not an
    # empty file the UI then reads as garbage.
    printf '%s\n' "$json" > "${BT_STATUS_FILE}.tmp" && mv -f "${BT_STATUS_FILE}.tmp" "$BT_STATUS_FILE"
}

# Devices that stall on a codec are recorded here by bt_codec_select.sh
# (one "MAC CODEC" per line) and skipped by auto-select / best_codec.
BT_CODEC_DENYLIST="${BT_CODEC_DENYLIST:-${STATE_DIR}/codec_denylist}"

# Rank A2DP codecs for "best quality" decisions (higher is better)
codec_rank() {
    case "$1" in
        LDAC) echo 5 ;;
        aptX-HD) echo 4 ;;
        aptX) echo 3 ;;
        AAC) echo 2 ;;
        SBC) echo 1 ;;
        *) echo 0 ;;
    esac
}

# True if this device is known to stall on the codec
bt_codec_denied() {
    local mac="$1" codec="$2"
    [[ -f "$BT_CODEC_DENYLIST" ]] && grep -qixF "${mac} ${codec}" "$BT_CODEC_DENYLIST"
}

# Print the bluealsa a2dp-source PCM D-Bus path for a device (empty if none).
# Never returns non-zero, so `var="$(bt_a2dp_pcm_path ...)"` is safe under
# set -e even when no PCM exists yet.
bt_a2dp_pcm_path() {
    local mac="$1"
    command -v bluealsa-cli >/dev/null 2>&1 || return 0
    bluealsa-cli list-pcms 2>/dev/null \
        | grep -i "dev_${mac//:/_}" | grep -F "/a2dpsrc/" | head -1 | awk '{print $1}' || true
}

# True only when bluealsa can be asked AND has no a2dp-source PCM for MAC.
# Without bluealsa-cli (stock Bookworm bluez-alsa) the answer is unknowable, and
# unknowable must not read as missing: it made every 45 s retry tick reconnect a
# speaker that was streaming fine, and codec-prime it — a test clip each time.
bt_a2dp_missing() {
    command -v bluealsa-cli >/dev/null 2>&1 || return 1
    [[ -z "$(bt_a2dp_pcm_path "$1")" ]]
}

# Wait until the a2dp-source playback PCM exists in bluealsa (arg 2 = seconds).
# Returns 0 immediately on stock installs without bluealsa-cli.
bt_wait_a2dp_pcm() {
    local mac="$1" secs="${2:-12}" i=0 max
    command -v bluealsa-cli >/dev/null 2>&1 || return 0
    max=$((secs * 2))
    while (( i < max )); do
        [[ -n "$(bt_a2dp_pcm_path "$mac")" ]] && return 0
        sleep 0.5
        i=$((i + 1))
    done
    return 1
}

# Wait until BlueZ knows the device (pre-pair discovery). Returns fast when
# already cached; otherwise scans and stops on first sighting instead of
# burning the whole discovery window.
bt_wait_device_visible() {
    local mac="$1" secs="${2:-15}" scanner="" deadline
    if bluetoothctl devices 2>/dev/null | grep -qi "^Device ${mac}"; then
        return 0
    fi
    bluetoothctl --timeout "$secs" scan on >/dev/null 2>&1 &
    scanner=$!
    deadline=$((SECONDS + secs))
    while (( SECONDS < deadline )); do
        if bluetoothctl devices 2>/dev/null | grep -qi "^Device ${mac}"; then
            kill "$scanner" 2>/dev/null || true
            wait "$scanner" 2>/dev/null || true
            return 0
        fi
        sleep 0.5
    done
    wait "$scanner" 2>/dev/null || true
    return 1
}

# BlueZ caches remote A2DP endpoints per device; after the local media
# application changes (e.g. new codecs), the stale cache makes every
# profile connect fail with "Unable to select SEP". Wiping the cache file
# (NOT the pairing keys in info) forces a fresh AVDTP discovery.
bt_clear_endpoint_cache() {
    local mac="$1"
    # The restart below drops every in-memory pairing: an unbonded speaker
    # (IKEA KALLSUP) would need pairing again, which is worse than the cache.
    if bt_device_paired "$mac" && ! bt_device_bonded "$mac"; then
        warn "not clearing BlueZ endpoint cache for ${mac}: it is paired but not bonded, and restarting bluetoothd would forget the pairing"
        return 1
    fi
    warn "clearing BlueZ endpoint cache for ${mac} (stale SEPs) — restarting bluetoothd"
    systemctl stop bluetooth
    rm -f /var/lib/bluetooth/*/cache/"$mac" 2>/dev/null || true
    systemctl start bluetooth
    sleep 3
    systemctl try-restart bluealsa.service 2>/dev/null || true
    sleep 2
    bt_ensure_ready
}

# SBC-XQ (dual channel) vs standard SBC is chosen per speaker, but it can only be
# chosen at negotiation: a live AVDTP reconfigure made both the IKEA KALLSUP and
# the JBL Go 3 drop the link (Close timed out, then "Host is down"). bluealsa's
# --sbc-quality decides what it negotiates, so set that before connecting.
# /etc runs xq (the default); a runtime drop-in in /run switches to high for a
# speaker denylisted as "SBC-XQ". tmpfs: no SD write, gone on reboot.
BLUEALSA_ETC_DROPIN=/etc/systemd/system/bluealsa.service.d/10-hd-codecs.conf
BLUEALSA_RUN_DROPIN=/run/systemd/system/bluealsa.service.d/50-sbc-quality.conf

bt_sbc_quality_for() {
    if bt_codec_denied "$1" "SBC-XQ"; then echo high; else echo xq; fi
}

bt_bluealsa_quality() {
    systemctl show bluealsa.service -p ExecStart --value 2>/dev/null \
        | grep -oE -- '--sbc-quality=[a-z]+' | head -1 | cut -d= -f2 || true
}

# Restart bluealsa in the mode MAC needs, if it isn't already. Only for an
# about-to-connect device: a restart drops whatever is streaming.
bt_prepare_bluealsa() {
    local mac="$1" want cur base
    [[ -f "$BLUEALSA_ETC_DROPIN" ]] || return 0  # stock bluealsa: no modes to pick
    want="$(bt_sbc_quality_for "$mac")"
    cur="$(bt_bluealsa_quality)"
    [[ -n "$cur" && "$cur" != "$want" ]] || return 0
    log "bluealsa: SBC quality ${cur} -> ${want} for ${mac}"
    if [[ "$want" == "xq" ]]; then
        rm -f "$BLUEALSA_RUN_DROPIN"
    else
        base="$(grep -E '^ExecStart=.+' "$BLUEALSA_ETC_DROPIN" | tail -1 | cut -d= -f2-)"
        [[ -n "$base" ]] || return 0
        mkdir -p "$(dirname "$BLUEALSA_RUN_DROPIN")"
        printf '# Written by bt_prepare_bluealsa (_common.sh) for %s\n[Service]\nExecStart=\nExecStart=%s\n' \
            "$mac" "$(sed -E "s/--sbc-quality=[a-z]+/--sbc-quality=${want}/" <<<"$base")" \
            > "$BLUEALSA_RUN_DROPIN"
    fi
    systemctl daemon-reload
    systemctl restart bluealsa.service || { warn "bluealsa restart failed"; return 0; }
    local i
    for i in {1..20}; do
        bluealsa-cli status >/dev/null 2>&1 && return 0
        sleep 0.5
    done
    warn "bluealsa not answering after restart"
}

bt_connect_session() {
    local mac="$1"
    local logfile="/tmp/bt_connect_${mac//:/_}.log"
    local lock="${RUN_DIR}/btctl.lock"
    mkdir -p "$RUN_DIR"
    exec 9>"$lock"
    flock -w 30 9 || die "bluetoothctl busy (another connect in progress)"
    bt_ensure_ready
    : >"$logfile"
    bluetoothctl trust "$mac" >>"$logfile" 2>&1 || true
    # Connected is not enough. After bluetoothd or bluealsa restarts a speaker
    # can sit "Connected" with no A2DP stream for minutes (ACL + AVRCP only),
    # and returning here left it silent. `bluetoothctl connect` on a connected
    # device brings up the missing profiles — and, Pi-initiated, it also gets
    # AVRCP volume registered, which a speaker-initiated reconnect skipped.
    if bt_device_connected "$mac"; then
        bt_a2dp_missing "$mac" || return 0
        log "connected without an A2DP stream — connecting the audio profile"
    fi
    bt_prepare_bluealsa "$mac"
    # One-shot connect blocks on the D-Bus Connect() reply — event-driven,
    # unlike the old fixed-sleep heredoc. Profiles can trail the reply, so
    # verify with a short poll.
    timeout 20 bluetoothctl connect "$mac" >>"$logfile" 2>&1 || true
    local i
    for i in {1..10}; do
        bt_device_connected "$mac" && return 0
        sleep 0.5
    done
    return 1
}

# Known-devices memory for the UI "My devices" list and autoconnect ordering.
KNOWN_DEVICES_FILE="${KNOWN_DEVICES_FILE:-${STATE_DIR}/known_devices.json}"

# Record a successful connect (name, timestamp, count). Deduped to one write
# per 60 s per device (SD wear); atomic tmp+mv. Never fails the caller.
bt_mark_connected() {
    local mac="$1" name="${2:-}"
    command -v jq >/dev/null 2>&1 || return 0
    mkdir -p "$STATE_DIR"
    local now epoch prev cur
    now="$(date -Iseconds)"
    epoch="$(date +%s)"
    cur="$(cat "$KNOWN_DEVICES_FILE" 2>/dev/null || echo '{}')"
    echo "$cur" | jq -e . >/dev/null 2>&1 || cur='{}'
    prev="$(echo "$cur" | jq -r --arg mac "$mac" '.devices[$mac].last_connected_epoch // 0')"
    (( epoch - prev < 60 )) && return 0
    echo "$cur" | jq --arg mac "$mac" --arg name "$name" --arg now "$now" --argjson epoch "$epoch" '
        .version = 1
        | .devices = (.devices // {})
        | .devices[$mac] = ((.devices[$mac] // {}) + {
            name: (if $name != "" then $name else (.devices[$mac].name // null) end),
            last_connected: $now,
            last_connected_epoch: $epoch,
            connect_count: ((.devices[$mac].connect_count // 0) + 1)
        })' > "${KNOWN_DEVICES_FILE}.tmp" \
        && mv "${KNOWN_DEVICES_FILE}.tmp" "$KNOWN_DEVICES_FILE" \
        || warn "known_devices update failed for ${mac}"
}

bt_known_forget() {
    local mac="$1"
    command -v jq >/dev/null 2>&1 || return 0
    [[ -f "$KNOWN_DEVICES_FILE" ]] || return 0
    jq --arg mac "$mac" 'del(.devices[$mac])' "$KNOWN_DEVICES_FILE" > "${KNOWN_DEVICES_FILE}.tmp" \
        && mv "${KNOWN_DEVICES_FILE}.tmp" "$KNOWN_DEVICES_FILE" \
        || warn "known_devices forget failed for ${mac}"
}