#!/usr/bin/env bash
# SAFYDO — enable/disable the onboard WiFi radio (dtoverlay=disable-wifi).
#
# Why: the Zero 2W shares one 2.4 GHz radio between WiFi and BT — with WiFi
# off, A2DP gets the whole airtime. disable-wifi cuts only the WLAN half of
# the combo chip; onboard Bluetooth keeps working. The overlay is model-generic
# and works the same on the 3 A+ — note that board is dual-band, so parking
# WiFi on 5 GHz is a valid alternative to switching it off (leaves the single
# USB port free for storage).
#
# Network afterwards comes from a USB dongle (ethernet or WiFi — handled by
# NetworkManager) or, on the Zero 2W only, the USB dev link (usb_gadget.sh /
# docs/usb-dev-link.md).
#
# SD-card recovery if locked out: mount the boot partition on a PC and delete
# the block between the SAFYDO onboard-wifi markers in config.txt.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"  # log/warn/die + boot_config_path

BEGIN_MARK="# --- SAFYDO onboard-wifi-disable begin ---"
END_MARK="# --- SAFYDO onboard-wifi-disable end ---"

boot_cfg() {
    local cfg
    cfg="$(boot_config_path)"
    [[ -n "$cfg" ]] || die "config.txt not found"
    echo "$cfg"
}

block_present() { grep -qF "$BEGIN_MARK" "$(boot_cfg)"; }

status() {
    local cfg
    cfg="$(boot_cfg)"
    if block_present; then
        echo "config.txt: onboard WiFi DISABLED (takes effect at boot)"
    else
        echo "config.txt: onboard WiFi enabled"
    fi
    if onboard_wifi_silent; then
        echo "mode:       SILENT since $(cat "$ONBOARD_WIFI_SILENT_MARK") (driver loaded, radio blocked)"
        local r
        for r in /sys/class/rfkill/rfkill*; do
            [[ "$(cat "$r/type" 2>/dev/null)" == "wlan" ]] || continue
            echo "rfkill:     $(cat "$r/name") soft=$(cat "$r/soft") hard=$(cat "$r/hard") $(readlink -f "$r/device" | grep -q /usb && echo usb || echo onboard)"
        done
    fi
    echo "wifi phys:  $(ls /sys/class/ieee80211 2>/dev/null | tr '\n' ' ')"
    echo "wlan ifs:   $(ls -d /sys/class/net/*/wireless 2>/dev/null | xargs -r -n1 dirname | xargs -r -n1 basename | tr '\n' ' ')"
    echo "default rt: $(ip -4 route show default 2>/dev/null | head -n1)"
    echo "board/os:   $(platform_board)/$(platform_os)"
    echo "usb uplink: $(usb_uplink_iface) (dongle with carrier + IP)"
    if board_supports_gadget; then
        echo "usb link:   $(systemctl is-active usb-gadget.service 2>/dev/null || true) ($(ip -br addr show usb0 2>/dev/null || echo usb0 missing))"
    else
        echo "usb link:   n/a on this board (GPIO serial console is the fallback)"
    fi
}

checklist() {
    if board_supports_gadget; then
        cat >&2 <<EOF
Refusing to disable onboard WiFi without --confirm. Verify first:
  1. USB dev link works: tether the Pi's USB data port to the PC, then
     'ssh <user>@10.55.0.1' or 'screen /dev/ttyACM0 115200' must succeed.
  2. If you rely on a network dongle, plug it (via OTG adapter) and check
     'scripts/dongle_status.sh' shows an interface with an IP.
Then re-run:  sudo $0 disable --confirm
(FORCE=1 skips all checks — only with physical access to the SD card.)
EOF
    else
        cat >&2 <<EOF
Refusing to disable onboard WiFi without --confirm. On this board there is no
USB gadget dev link, so the dongle IS the only network path. Verify first:
  1. 'scripts/dongle_status.sh' shows the dongle interface with an IP and the
     default route pointing at it.
  2. You can SSH in over that address right now (not over onboard WiFi).
  3. Recovery if it still goes wrong: GPIO serial console on pins 6/8/10
     (needs a USB-TTL adapter), or delete the marker block in config.txt with
     the SD card in a PC.
Then re-run:  sudo $0 disable --confirm
(FORCE=1 skips all checks — only with physical access to the SD card.)
EOF
    fi
    exit 1
}

disable() {
    [[ "${EUID}" -eq 0 ]] || die "run as root"
    local cfg
    cfg="$(boot_cfg)"
    if block_present; then
        clear_silent
        log "already disabled in ${cfg} — reboot to apply if you haven't"
        return 0
    fi
    # Leaving silent mode for the overlay needs no lockout guard: in silent
    # mode the onboard radio never carried the box.
    if onboard_wifi_silent; then
        clear_silent
        FORCE=1
    fi
    if [[ "${FORCE:-}" != "1" ]]; then
        # The lockout guard: something other than the onboard radio has to be
        # able to reach this box afterwards. A live USB dongle counts on every
        # board; on the Zero 2W a staged USB gadget dev link counts too. The
        # gadget used to be the *only* thing accepted there, which refused
        # perfectly safe boards that were sitting on an ethernet dongle with no
        # gadget staged.
        local uplink gadget_ready=false
        uplink="$(usb_uplink_iface)"
        if board_supports_gadget \
            && grep -q "dtoverlay=dwc2,dr_mode=otg" "$cfg" \
            && systemctl is-enabled usb-gadget.service >/dev/null 2>&1; then
            gadget_ready=true
        fi
        if [[ -n "$uplink" ]]; then
            log "USB uplink present: ${uplink} — safe to drop onboard WiFi"
        elif $gadget_ready; then
            log "USB gadget dev link staged — safe to drop onboard WiFi (tether to recover)"
        elif board_supports_gadget; then
            die "no USB dongle with carrier + IP and no staged USB dev link (run install.sh first), or FORCE=1 with SD-card access"
        else
            die "no USB network dongle with carrier + IP — plug it in first (scripts/dongle_status.sh), or FORCE=1 with SD-card access"
        fi
        [[ "${1:-}" == "--confirm" ]] || checklist
    fi
    {
        echo ""
        echo "$BEGIN_MARK"
        echo "# Onboard WiFi off: BT gets the whole 2.4 GHz radio. BT unaffected."
        echo "dtoverlay=disable-wifi"
        echo "$END_MARK"
    } >> "$cfg"
    clear_silent
    log "onboard WiFi disabled in ${cfg} — reboot to apply"
    # Name only the recovery paths this board actually has. Listing the USB
    # tether on a board with no gadget-capable port sends someone chasing a
    # link that cannot exist, at the one moment they are already locked out.
    if board_supports_gadget; then
        log "recovery: USB tether (ssh <user>@10.55.0.1 / serial ttyACM0),"
        log "          GPIO UART pins 6/8/10, or delete the marker block on the SD card"
    else
        log "recovery: with a WiFi adapter fitted, the setup AP rises by itself"
        log "          ~90 s after the uplink goes away — join \"${AP_SSID:-Safydo}\";"
        log "          otherwise GPIO UART pins 6/8/10, or delete the marker block"
        log "          on the SD card"
    fi
}

remove_block() {
    local cfg tmp
    cfg="$(boot_cfg)"
    block_present || return 0
    tmp="$(mktemp)"
    awk -v b="$BEGIN_MARK" -v e="$END_MARK" \
        '$0==b{skip=1; next} $0==e{skip=0; next} !skip{print}' "$cfg" > "$tmp"
    cp "$tmp" "$cfg"
    rm -f "$tmp"
}

SILENT_NM_CONF=/etc/NetworkManager/conf.d/90-safydo-onboard-wifi-silent.conf
SILENT_UDEV_RULE=/etc/udev/rules.d/87-safydo-onboard-wifi-silent.rules

clear_silent() {
    onboard_wifi_silent || [[ -e "$SILENT_NM_CONF" || -e "$SILENT_UDEV_RULE" ]] || return 0
    rm -f "$ONBOARD_WIFI_SILENT_MARK" "$SILENT_NM_CONF" "$SILENT_UDEV_RULE"
    log "silent mode cleared"
}

enable() {
    [[ "${EUID}" -eq 0 ]] || die "run as root"
    clear_silent
    if ! block_present; then
        log "onboard WiFi already enabled in $(boot_cfg)"
        return 0
    fi
    remove_block
    log "onboard WiFi re-enabled in $(boot_cfg) — reboot to apply"
}

# The WiFi driver loads (the chip gets its firmware and coexistence settings)
# but the radio never transmits: rfkill soft block from the moment it appears
# (udev), NetworkManager leaves it unmanaged, wireless_ifaces() skips it (no
# WiFi client, no setup AP), and onboard_wifi_resilence re-blocks it after
# anything that unblocks all WiFi. Radio policy unchanged: onboard = BT only.
silent() {
    [[ "${EUID}" -eq 0 ]] || die "run as root"
    mkdir -p "$(dirname "$ONBOARD_WIFI_SILENT_MARK")" /etc/NetworkManager/conf.d
    date -Is > "$ONBOARD_WIFI_SILENT_MARK"
    cat > "$SILENT_NM_CONF" <<'EOF'
# SAFYDO onboard WiFi silent mode (scripts/wifi_onboard.sh): driver loaded, radio unused.
[keyfile]
unmanaged-devices=driver:brcmfmac
EOF
    cat > "$SILENT_UDEV_RULE" <<'EOF'
# SAFYDO onboard WiFi silent mode (scripts/wifi_onboard.sh): block the onboard
# (SDIO) radio as soon as it appears; USB dongles are not matched.
ACTION=="add", SUBSYSTEM=="rfkill", ATTR{type}=="wlan", DEVPATH=="*/mmc*", ATTR{soft}="1"
EOF
    # systemd-rfkill restores each radio's saved state at boot, after udev: a
    # saved "0" from the days the onboard WiFi ran would unblock it again.
    local f
    for f in /var/lib/systemd/rfkill/*:wlan; do
        [[ -e "$f" && "$f" != *usb* ]] && echo 1 > "$f"
    done
    onboard_wifi_resilence
    if block_present; then
        remove_block
        log "onboard WiFi driver will load at the next boot, radio blocked — reboot to apply"
    else
        log "onboard WiFi set to silent (driver loaded, radio blocked)"
    fi
    log "undo: sudo $0 disable --confirm   (back to dtoverlay=disable-wifi)"
}

case "${1:-}" in
    disable) shift; disable "$@" ;;
    enable)  enable ;;
    silent)  silent ;;
    status)  status ;;
    *)       echo "Usage: $0 status|disable [--confirm]|enable|silent" >&2; exit 1 ;;
esac
