#!/usr/bin/env bash
# audio-player-fmtx.service: the FM transmitter (txengine) on GPIO 4. See docs/fm-tx.md.
#
# Started and stopped by the backend only (the unit has no [Install]): the switch
# is the /run marker, so a reboot never puts the box back on the air by itself
# unless fmtx.on_boot says so. Flags come from `python3 -m backend.services.fmtx
# args`, the same validator the API uses; nothing here starts on a setting that
# did not pass it.
#
# Audio arrives on the FIFO as raw S16LE from fmtx_tap.py, which records its
# rate in fmtx.rate: 48 kHz with no speaker (mpv is fixed to it there), the
# speaker's rate next to one (the backend restarts us when it moves).
# The FIFO is opened read-write, so txengine never sees an end of input while
# mpv reopens its side.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

TXENGINE="${TXENGINE:-/usr/local/bin/txengine}"
FIFO="${RUN_DIR}/fmtx.fifo"
SOCK="${RUN_DIR}/fmtx.sock"
STATUS="${RUN_DIR}/fmtx.status"
RATE_FILE="${RUN_DIR}/fmtx.rate"
STARTED="${RUN_DIR}/fmtx.started"

[[ -x "$TXENGINE" ]] || die "txengine not installed at ${TXENGINE}"
[[ -f "${RUN_DIR}/fmtx_on" ]] || die "FM TX is switched off (no ${RUN_DIR}/fmtx_on)"
[[ -p "$FIFO" ]] || { rm -f "$FIFO"; mkfifo -m 600 "$FIFO"; }
# The loopback card the no-speaker path plays into (mpv_daemon.sh loads it too).
/usr/sbin/modprobe snd-aloop 2>/dev/null || true

mapfile -t ARGS < <(cd "$INSTALL_DIR" && python3 -m backend.services.fmtx args)
(( ${#ARGS[@]} > 4 )) || die "no valid FM TX settings"
[[ "${ARGS[0]} ${ARGS[1]}" == "wfm tx" ]] || die "unexpected settings output"

RATE=48000
CHANNELS=2
if [[ -r "$RATE_FILE" ]]; then
    read -r r c < "$RATE_FILE" || true
    if [[ "${r:-}" =~ ^[0-9]{4,6}$ && "${c:-}" =~ ^[12]$ ]] && (( r >= 8000 && r <= 192000 )); then
        RATE="$r"
        CHANNELS="$c"
    fi
fi
echo "$RATE $CHANNELS" > "$STARTED"

# Keep the meter line (4 Hz: the FM TX tab's output meter) in tmpfs for the UI; everything else (warnings,
# errors, the start-up plan) goes to the journal.
status_filter() {
    local line
    while IFS= read -r line; do
        if [[ "$line" == *" status: "* ]]; then
            printf '%s\n' "$line" > "$STATUS"
        else
            printf '%s\n' "$line"
        fi
    done
}

rm -f "$STATUS"
log "txengine ${ARGS[*]} (input ${RATE} Hz x ${CHANNELS})"
exec "$TXENGINE" "${ARGS[@]}" \
    -a - --raw-rate "$RATE" --raw-channels "$CHANNELS" --on-end wait \
    --ctl-socket "$SOCK" --status-interval 0.25 \
    <>"$FIFO" 2> >(status_filter)
