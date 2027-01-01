#!/usr/bin/env bash
# Add or remove the FM tuner block in config.txt. Takes effect at the next reboot.
#   radio_overlay.sh enable [dabboard|si4705]   (dabboard when not given)
#   radio_overlay.sh disable | status | board
# One block, one tuner: both use the Pi's I2S, so they never share a board.
# config.txt lives on FAT, so write a copy, sync, rename, sync: a power cut then
# leaves the old file or the new one, never half of one.
set -euo pipefail

BEGIN="# BEGIN SAFYDO RADIO"
END="# END SAFYDO RADIO"
# RADIO_CONFIG_TXT: a stand-in file, for testing this script off the board.
CONFIG="${RADIO_CONFIG_TXT:-/boot/firmware/config.txt}"
[[ -f "$CONFIG" || -n "${RADIO_CONFIG_TXT:-}" ]] || CONFIG="/boot/config.txt"
[[ -f "$CONFIG" ]] || { echo "config.txt not found" >&2; exit 1; }

present() { grep -qxF "$BEGIN" "$CONFIG"; }

board() {
    if ! present; then echo none
    elif sed -n "/^${BEGIN}\$/,/^${END}\$/p" "$CONFIG" | grep -q 'card-name=si4705'; then echo si4705
    else echo dabboard
    fi
}

replace_config() {
    sync
    mv "${CONFIG}.new" "$CONFIG"
    sync
}

block() {
    case "$1" in
        dabboard)
            cat <<BLOCK
${BEGIN}
[all]
dtparam=spi=on
dtparam=i2s=on
dtoverlay=ugreen-dabboard
${END}
BLOCK
            ;;
        si4705)
            # The Pi is I2S clock master (adau7002-simple: a capture-only codec
            # that never drives the clocks); card named si4705. RST (GPIO 17) is
            # an output held low from boot, so the chip stays in reset; INT
            # (GPIO 27) must be low while RST rises, so it gets a pull-down.
            cat <<BLOCK
${BEGIN}
[all]
dtparam=i2c_arm=on
dtparam=i2s=on
dtoverlay=adau7002-simple,card-name=si4705
gpio=17=op,dl
gpio=27=ip,pd
${END}
BLOCK
            ;;
        *) echo "unknown tuner: $1" >&2; exit 2 ;;
    esac
}

need_root() { [[ -n "${RADIO_CONFIG_TXT:-}" || "${EUID}" -eq 0 ]] || { echo "radio_overlay.sh requires root" >&2; exit 1; }; }

case "${1:-}" in
    enable)
        need_root
        want="${2:-dabboard}"
        block "$want" >/dev/null  # validates the name before anything is touched
        current="$(board)"
        [[ "$current" == "$want" ]] && exit 0
        cp -p "$CONFIG" "${CONFIG}.bak-radio"
        # Drop another tuner's block first: one block, one tuner.
        sed "/^${BEGIN}\$/,/^${END}\$/d" "$CONFIG" > "${CONFIG}.stripped"
        # A config.txt without a final newline would get the BEGIN marker glued
        # to its last line: `present` then never matches, so disable cannot
        # remove the block and every enable appends another one.
        {
            cat "${CONFIG}.stripped"
            [[ ! -s "${CONFIG}.stripped" || -z "$(tail -c1 "${CONFIG}.stripped")" ]] || echo
            block "$want"
        } > "${CONFIG}.new"
        rm -f "${CONFIG}.stripped"
        replace_config
        ;;
    disable)
        need_root
        present || exit 0
        cp -p "$CONFIG" "${CONFIG}.bak-radio"
        sed "/^${BEGIN}\$/,/^${END}\$/d" "$CONFIG" > "${CONFIG}.new"
        replace_config
        ;;
    status)
        present && echo enabled || echo disabled
        ;;
    board)
        board
        ;;
    *)
        echo "usage: $0 enable [dabboard|si4705] | disable | status | board" >&2
        exit 2
        ;;
esac
