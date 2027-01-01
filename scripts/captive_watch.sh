#!/usr/bin/env bash
# Raise the setup AP when the box has no way onto the network.
#
# Without this there is a chicken-and-egg: the captive portal is the tool for
# joining an unknown WiFi, but the only ways to start it were the web UI (which
# needs network) and SSH (which needs network, or a serial cable). Swap the
# ethernet dongle for a WiFi one in a place whose SSID the box has never seen
# and there is no way in at all.
#
# Deliberately conservative — an AP appearing by surprise is its own problem:
#   - opt-in, via network.captive_portal_enabled in player.yaml
#   - needs a wireless device (an AP needs a radio)
#   - needs GRACE_TICKS consecutive misses, so a slow DHCP lease or a dongle
#     still enumerating never triggers it
#   - never runs while a captive session is already up
#   - stands down by itself once a real uplink appears on another adapter
#     (only for an AP it raised itself)
#   - retries the saved WiFi now and then: a box with one WiFi adapter cannot
#     see its home network while that adapter is the AP, so after a router
#     restart it would otherwise stay on the setup AP for good. An AP this
#     watcher raised steps down when nobody is on it and a saved WiFi exists
#     (after 3 min, then 6, 12, at most every 15 min); NetworkManager then has
#     GRACE_TICKS x 30 s to join, else the AP comes back as before.
#
# Usage: captive_watch.sh [--once]
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

STATE_FILE="${RUN_DIR}/captive_watch.misses"
GRACE_TICKS="${GRACE_TICKS:-3}"
DEAD_FILE="${RUN_DIR}/captive_watch.dead"

enabled() {
    local flag
    flag="$(cfg_get network.captive_portal_enabled 2>/dev/null || echo false)"
    [[ "${flag,,}" == "true" || "${flag}" == "1" ]]
}

reset_misses() { rm -f "$STATE_FILE" 2>/dev/null || true; }

# "<next retry epoch> <interval s>". Kept outside the portal's run dir, which
# captive_portal.sh stop removes.
RETRY_FILE="${RUN_DIR}/captive_watch.retry"
RETRY_FIRST="${RETRY_FIRST:-180}"
RETRY_MAX="${RETRY_MAX:-900}"

reset_retry() { rm -f "$RETRY_FILE" 2>/dev/null || true; }

# Arm the next client retry one interval from now (default: the first step).
arm_retry() {
    local interval="${1:-$RETRY_FIRST}"
    mkdir -p "$RUN_DIR" 2>/dev/null || true
    echo "$(( $(date +%s) + interval )) ${interval}" > "$RETRY_FILE" 2>/dev/null || true
}

saved_wifi_profiles() {
    nmcli -t -f TYPE con show 2>/dev/null | grep -c '^802-11-wireless$' || true
}

ap_iface() {
    sed -n 's/^interface=//p' "${RUN_DIR}/captive/hostapd.conf" 2>/dev/null | head -1
}

ap_clients() {
    local ifc
    ifc="$(ap_iface)"
    [[ -n "$ifc" ]] || { echo 0; return; }
    iw dev "$ifc" station dump 2>/dev/null | grep -c '^Station' || true
}

# hostapd runs and the AP has its address. After the adapter was pulled out, or
# hostapd crashed, only the state file is left of it.
ap_alive() {
    systemctl is-active --quiet audio-player-captive-hostapd.service || return 1
    local ifc
    ifc="$(ap_iface)"
    [[ -n "$ifc" ]] && ip -4 addr show dev "$ifc" 2>/dev/null | grep -q 'inet 192\.168\.4\.1/'
}

# The AP this watcher raised holds the only radio: hand it back to the saved
# WiFi for a while when nobody is using the AP.
maybe_retry_client() {
    [[ "$(saved_wifi_profiles)" -gt 0 ]] || return 0
    local next interval now
    read -r next interval 2>/dev/null < "$RETRY_FILE" || { arm_retry; return 0; }
    [[ "$next" =~ ^[0-9]+$ && "$interval" =~ ^[0-9]+$ ]] || { arm_retry; return 0; }
    now="$(date +%s)"
    (( now >= next )) || return 0
    if [[ "$(ap_clients)" -gt 0 ]]; then
        # Someone is on the setup page: never pull the AP from under them.
        arm_retry "$interval"
        return 0
    fi
    log "setup AP idle — stepping down to retry the saved WiFi"
    local doubled=$(( interval * 2 ))
    (( doubled > RETRY_MAX )) && doubled="$RETRY_MAX"
    # Read again when the AP comes back up (arm_retry with this interval).
    # Before the stop: joining a network can outlast this unit's time limit.
    echo "0 ${doubled}" > "$RETRY_FILE" 2>/dev/null || true
    "${SCRIPT_DIR}/captive_portal.sh" stop || { warn "captive portal stop failed"; arm_retry "$interval"; return 0; }
    reset_misses
}

bump_misses() {
    local n=0
    [[ -f "$STATE_FILE" ]] && n="$(cat "$STATE_FILE" 2>/dev/null || echo 0)"
    [[ "$n" =~ ^[0-9]+$ ]] || n=0
    n=$((n + 1))
    mkdir -p "$RUN_DIR" 2>/dev/null || true
    echo "$n" > "$STATE_FILE" 2>/dev/null || true
    echo "$n"
}

main() {
    # No wireless adapter and no AP up: there is nothing this watcher could
    # do, so it does not start Python (enabled) or ping the gateway
    # (have_uplink) every 30 s on a box whose uplink is a wired dongle.
    if [[ ! -e "${RUN_DIR}/captive/state" && -z "$(first_wireless_iface)" ]]; then
        exit 0
    fi
    enabled || { reset_misses; exit 0; }

    # Already serving the portal. One this watcher raised stands down by itself
    # once a real uplink is back (say an ethernet dongle is plugged in): exiting
    # here unconditionally left the AP up for good, the WiFi adapter unmanaged,
    # and the box off its saved network until someone stopped it by hand. One a
    # person started from the UI is theirs to stop. With a single radio the AP
    # cannot see the home network return — only a second adapter can end it.
    if [[ -e "${RUN_DIR}/captive/state" ]]; then
        if ! ap_alive; then
            # Twice in a row: it may be starting or stopping right now.
            if [[ -e "$DEAD_FILE" ]]; then
                log "the setup AP is gone — cleaning up after it"
                "${SCRIPT_DIR}/captive_portal.sh" stop || warn "captive portal stop failed"
                rm -f "$DEAD_FILE"
                reset_misses
            else
                : > "$DEAD_FILE" 2>/dev/null || true
            fi
            exit 0
        fi
        rm -f "$DEAD_FILE"
        if [[ -e "${RUN_DIR}/captive/auto" ]] && have_uplink; then
            log "uplink is back — taking down the setup AP this watcher raised"
            "${SCRIPT_DIR}/captive_portal.sh" stop || warn "captive portal stop failed"
            reset_misses
            reset_retry
        elif [[ -e "${RUN_DIR}/captive/auto" ]]; then
            maybe_retry_client
        fi
        exit 0
    fi

    if have_uplink; then
        reset_misses
        reset_retry
        exit 0
    fi

    local wifi
    wifi="$(first_wireless_iface)"
    if [[ -z "$wifi" ]]; then
        # No radio to host an AP on. Say so once, then stay quiet: on a box
        # whose uplink is a wired dongle this is the normal state while it is
        # unplugged, and logging every tick would be noise.
        [[ -f "$STATE_FILE" ]] || log "no uplink and no wireless adapter — cannot raise a setup AP"
        bump_misses >/dev/null
        exit 0
    fi

    local misses
    misses="$(bump_misses)"
    if (( misses < GRACE_TICKS )); then
        log "no uplink (${misses}/${GRACE_TICKS}) — setup AP in ~$(( (GRACE_TICKS - misses) * 30 ))s if this persists"
        exit 0
    fi

    log "no uplink after ${misses} checks — raising the setup AP on ${wifi}"
    if AP_IF="$wifi" "${SCRIPT_DIR}/captive_portal.sh" start; then
        # Marks the AP as ours, so the stand-down above never touches one a
        # person started. Lives in the portal's run dir, which stop removes.
        : > "${RUN_DIR}/captive/auto" 2>/dev/null || true
        reset_misses
        # Next try of the saved WiFi: the interval a previous step-down
        # doubled to, or the first step.
        local interval=""
        read -r _ interval 2>/dev/null < "$RETRY_FILE" || true
        [[ "$interval" =~ ^[0-9]+$ ]] || interval="$RETRY_FIRST"
        arm_retry "$interval"
    else
        warn "captive portal failed to start — will retry on the next tick"
    fi
}

[[ "${EUID}" -eq 0 ]] || die "run as root: sudo $0"
main "$@"
