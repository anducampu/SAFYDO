#!/usr/bin/env bash
# Which Bluetooth adapter SAFYDO uses: the onboard chip (default) or a USB dongle.
#
#   bt_adapter.sh status               JSON for the web UI, changes nothing
#   bt_adapter.sh set onboard|dongle   save the choice and switch now
#   bt_adapter.sh apply                make the box match the saved choice
#   bt_adapter.sh reset                restart a dongle that stopped answering;
#                                      if that fails, back to the onboard chip
#
# Exactly one adapter exists at a time, and it is always hci0, so nothing above
# has to know which one it is. bluetoothctl makes a dongle its default adapter the
# moment it appears (seen 2026-12-23), so one that wasn't chosen must not appear:
# btusb is blacklisted (/etc/modprobe.d/safydo-bt-dongle.conf) and loaded here by
# name. With the dongle in use the onboard driver is unbound instead.
#
# `apply` runs before bluetoothd at boot and whenever a dongle is plugged or
# pulled (udev/87-safydo-bt-dongle.rules). A chosen dongle that is missing or
# broken means the onboard chip, until it is back.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

FAILED="${RUN_DIR}/bt_dongle.failed"   # it did not work since it was plugged in
SENTINEL="${RUN_DIR}/reconnect.active" # retry timer and watchdog stand down (bt_ops_busy)
NOTE="${RUN_DIR}/bt_adapter.note"

wanted() { [[ "$(cfg_get bluetooth.adapter 2>/dev/null || true)" == "dongle" ]] && echo dongle || echo onboard; }
# By board, not by driver: at boot this runs before the driver has loaded.
has_onboard() {
    case "$(platform_board)" in zero2w|pi3aplus) return 0 ;; esac
    [[ -d "$BT_SERDEV_DRIVER" && -e /sys/bus/serial/devices/serial0-0 ]]
}
btusb_loaded() { [[ -d /sys/module/btusb ]]; }
daemon_up() { systemctl is-active --quiet bluetooth.service; }

# The USB device behind the first Bluetooth interface (class e0, subclass 1,
# protocol 1), driver or not.
dongle_dev() {
    local i
    for i in /sys/bus/usb/devices/*:*; do
        [[ "$(cat "$i/bInterfaceClass" "$i/bInterfaceSubClass" "$i/bInterfaceProtocol" 2>/dev/null | tr -d '\n')" == "e00101" ]] || continue
        dirname "$(readlink -f "$i")"
        return 0
    done
    return 1
}

wait_for() { # SECONDS COMMAND...
    local n=$(( $1 * 4 )) i
    shift
    for ((i = 0; i < n; i++)); do
        "$@" && return 0
        sleep 0.25
    done
    return 1
}

dongle_ready() {
    local h
    h="$(bt_usb_hci)" && bt_hci_initialised "$h"
}
dongle_up() {
    dongle_ready || return 1
    # bluetoothd powers it; before it runs (at boot) being there is enough.
    daemon_up || return 0
    [[ "$(bt_hci_state "$(bt_usb_hci)")" == up ]]
}

hold_watchers() { mkdir -p "$RUN_DIR"; echo $(( $(date +%s) + 90 )) > "$SENTINEL"; }
release_watchers() { rm -f "$SENTINEL"; }

drop_speakers() {
    daemon_up || return 0
    local mac
    while read -r _ mac _; do
        [[ -n "${mac:-}" ]] && timeout 8 bluetoothctl disconnect "$mac" >/dev/null 2>&1 || true
    done < <(timeout 8 bluetoothctl devices Connected 2>/dev/null || true)
}

after_switch() {
    release_watchers
    daemon_up || return 0
    bt_switched_off && return 0
    write_bt_status '{"connected": false, "codec": null, "device": null}'
    timeout 8 bluetoothctl pairable on >/dev/null 2>&1 || true
    rm -f "${RUN_DIR}/bt_watchdog.status"
    systemctl start --no-block audio-player-bt-retry.service 2>/dev/null || true
}

unload_btusb() {
    btusb_loaded || return 0
    timeout 20 modprobe -r btusb 2>/dev/null || warn "btusb did not unload"
}

use_dongle() {
    if dongle_ready && ! bt_serdev_hci >/dev/null; then
        return 0
    fi
    log "switching to the USB Bluetooth dongle"
    hold_watchers
    drop_speakers
    unload_btusb  # it may have come up as hci1
    if has_onboard; then
        # At boot, let its driver finish first (about 14 s on a Zero 2W).
        if ! daemon_up; then wait_for 25 bt_serdev_hci >/dev/null || true; fi
        bt_unbind_serdev serial0-0 || true
    fi
    modprobe btusb || warn "btusb did not load"
    if wait_for 15 dongle_up; then
        log "dongle ready: $(bt_usb_hci) $(bt_hci_bdaddr "$(bt_usb_hci)")"
        after_switch
        return 0
    fi
    warn "the dongle did not start"
    touch "$FAILED"
    echo "The dongle did not start, so the onboard Bluetooth is used" > "$NOTE"
    use_onboard
    return 1
}

use_onboard() {
    if ! has_onboard; then
        modprobe btusb 2>/dev/null || true  # no onboard chip here: a dongle is all there is
        return 0
    fi
    if ! btusb_loaded; then
        if bt_serdev_hci >/dev/null || ! daemon_up; then return 0; fi
    fi
    hold_watchers
    if btusb_loaded; then
        bt_usb_hci >/dev/null && drop_speakers
        unload_btusb
    fi
    if ! bt_serdev_hci >/dev/null; then
        if bt_switched_off; then
            log "Bluetooth is off: the onboard chip comes back when it is switched on"
            release_watchers
            return 0
        fi
        log "switching to the onboard Bluetooth"
        "${SCRIPT_DIR}/bt_recover.sh" || { release_watchers; return 1; }
    fi
    after_switch
}

apply() {
    local want i rc=0
    # Twice: a dongle pulled while the first pass was busy with it.
    for i in 1 2; do
        want="$(wanted)"
        if [[ "$want" == dongle ]] && [[ "${1:-}" == boot ]]; then
            wait_for 10 dongle_dev >/dev/null || true
        fi
        dongle_dev >/dev/null || rm -f "$FAILED"  # pulled: the next one gets its chance
        if [[ "$want" == dongle && ! -e "$FAILED" ]] && dongle_dev >/dev/null; then
            rm -f "$NOTE"
            use_dongle || rc=1
        else
            if [[ "$want" == onboard ]]; then
                rm -f "$NOTE"
            elif [[ ! -e "$FAILED" ]]; then
                echo "The dongle is not plugged in, so the onboard Bluetooth is used" > "$NOTE"
            fi
            use_onboard || rc=1
        fi
    done
    return "$rc"
}

reset_dongle() {
    local dev
    dev="$(dongle_dev)" || { apply; return; }
    log "restarting the dongle"
    hold_watchers
    unload_btusb
    # The USB way of pulling it out and plugging it in again.
    echo 0 > "$dev/authorized" 2>/dev/null || true
    sleep 1
    echo 1 > "$dev/authorized" 2>/dev/null || true
    sleep 1
    use_dongle
}

status() {
    local dev="" name="" id="" active=none
    if dev="$(dongle_dev)"; then
        name="$(cat "$dev/product" 2>/dev/null || true)"
        id="$(cat "$dev/idVendor" 2>/dev/null || true):$(cat "$dev/idProduct" 2>/dev/null || true)"
    fi
    if bt_serdev_hci >/dev/null; then active=onboard; elif bt_usb_hci >/dev/null; then active=dongle; fi
    python3 - "$(wanted)" "$active" "$dev" "$name" "$id" "$(cat "$NOTE" 2>/dev/null || true)" \
        "$(has_onboard && echo 1 || true)" <<'PY'
import json, sys
wanted, active, dev, name, ident, note, onboard = sys.argv[1:8]
print(json.dumps({"adapter": wanted, "active": active, "onboard": bool(onboard), "note": note,
                  "dongle": {"name": name, "id": ident} if dev else None}))
PY
}

lock() {
    mkdir -p "$RUN_DIR"
    exec 7>"${RUN_DIR}/bt_adapter.lock"
    flock -w 80 7 || die "another adapter switch is still running"
}

case "${1:-}" in
    status) status ;;
    set)
        [[ "${EUID}" -eq 0 ]] || die "run as root"
        [[ "${2:-}" == onboard || "${2:-}" == dongle ]] || die "usage: bt_adapter.sh set onboard|dongle"
        bt_switched_off && die "Bluetooth is switched off. Turn it on first"
        lock
        if [[ "$2" == dongle ]]; then
            dongle_dev >/dev/null || die "No USB Bluetooth dongle found"
            rm -f "$FAILED"
        fi
        cfg_set bluetooth.adapter "$2"
        apply || die "$(cat "$NOTE" 2>/dev/null || echo "the switch failed")"
        ;;
    apply)
        [[ "${EUID}" -eq 0 ]] || die "run as root"
        lock
        if daemon_up; then apply; else apply boot; fi
        ;;
    reset)
        [[ "${EUID}" -eq 0 ]] || die "run as root"
        lock
        reset_dongle
        ;;
    *) die "usage: bt_adapter.sh status|set onboard|dongle|apply|reset" ;;
esac
