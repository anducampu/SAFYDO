#!/usr/bin/env bash
# Switch Bluetooth off or on, live (no reboot).
#
#   bt_power.sh off     disconnect, power the adapter off, rfkill-block the radio
#   bt_power.sh on      unblock, power on, reconnect the speaker
#   bt_power.sh boot    re-apply the saved choice (bt_autoconnect.sh at boot)
#   bt_power.sh status  on|off
#
# Off is a user choice, not a fault, so every watcher stands down on
# bt_switched_off (_common.sh): auto-connect and its retry timer, the watchdog
# and bt_recover, bt_guard and xq_probe in the backend. Without that they would
# read the silent controller as a wedge and, on the 3 A+, power-cycle the chip.
# mpv restarts on a null output while off, so the player keeps answering.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
source "${SCRIPT_DIR}/_common.sh"

[[ "${EUID}" -eq 0 ]] || die "bt_power.sh requires root"

block() {
    command -v rfkill >/dev/null 2>&1 && rfkill "$1" bluetooth 2>/dev/null || true
}

hci_up() {
    local i
    for i in $(seq 1 "${1:-20}"); do
        bluetoothctl show 2>/dev/null | grep -q "Powered: yes" && return 0
        bluetoothctl power on >/dev/null 2>&1 || true
        sleep 0.5
    done
    return 1
}

# With a wired output (Codec Zero, USB sound card) on, mpv keeps playing there: the backend's
# route watcher (outputs.py) moves it off or onto the speaker within a second,
# without a restart. A restart here came back idle on plughw and nothing
# resumed it, so switching Bluetooth stopped the line out.
restart_mpv_unless_wired() {
    if wired_outputs sinks >/dev/null 2>&1; then
        return 0
    fi
    systemctl try-restart "$@" audio-player-mpv.service 2>/dev/null || true
}

go_off() {
    mkdir -p "$RUN_DIR"
    touch "$BT_OFF_MARK"
    cfg_set bluetooth.enabled false
    local mac
    while read -r _ mac _; do
        [[ -n "${mac:-}" ]] && bluetoothctl disconnect "$mac" >/dev/null 2>&1 || true
    done < <(bluetoothctl devices Connected 2>/dev/null)
    bluetoothctl power off >/dev/null 2>&1 || true
    block block
    write_bt_status '{"connected": false, "codec": null, "device": null, "switched_off": true}'
    restart_mpv_unless_wired
    log "Bluetooth off"
}

go_on() {
    rm -f "$BT_OFF_MARK"
    cfg_set bluetooth.enabled true
    block unblock
    # The adapter may have changed while it was off (dongle pulled).
    "${SCRIPT_DIR}/bt_adapter.sh" apply || true
    hci_up 20 || warn "adapter did not power on within 10 s"
    bluetoothctl pairable on >/dev/null 2>&1 || true
    write_bt_status '{"connected": false, "codec": null, "device": null}'
    rm -f "${RUN_DIR}/bt_watchdog.status"  # "off" until its next tick otherwise
    # mpv leaves the null output and waits for a speaker again, so one that
    # connects by itself later is heard; the boot unit reconnects the speaker.
    restart_mpv_unless_wired --no-block
    systemctl restart --no-block audio-player-bt-autoconnect.service 2>/dev/null || true
    log "Bluetooth on"
}

case "${1:-}" in
    off) go_off ;;
    on) go_on ;;
    boot)
        if [[ "$(cfg_get bluetooth.enabled 2>/dev/null)" =~ ^([Ff]alse|0|no|off)$ ]]; then
            mkdir -p "$RUN_DIR"
            touch "$BT_OFF_MARK"
            bluetoothctl power off >/dev/null 2>&1 || true
            block block
        else
            rm -f "$BT_OFF_MARK"
        fi
        ;;
    status) bt_switched_off && echo off || echo on ;;
    *) echo "usage: $0 on|off|boot|status" >&2; exit 2 ;;
esac
