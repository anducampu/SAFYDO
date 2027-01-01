#!/usr/bin/env bash
# Installs the version unpacked in /var/lib/audio-player/update/new, checks that
# the player came up with it, and puts the previous one back if not. Started by
# audio-player-update.service (docs/update.md), never by hand. A power cut
# anywhere in here is fine: the unit runs it again at the next start.
set -uo pipefail

INSTALL_DIR="${INSTALL_DIR:-/opt/rpi-audio-player}"
DIR="${UPDATE_DIR:-/var/lib/audio-player/update}"
RUN_DIR="${RUN_DIR:-/run/audio-player}"
API="${API:-http://127.0.0.1:8000}"
HEALTH_S="${HEALTH_S:-120}"
LOG="${DIR}/update.log"
MAX_TRIES=2

say()   { echo "[update] $*" | tee -a "$LOG"; }
phase() { mkdir -p "$RUN_DIR"; echo "$1" > "${RUN_DIR}/update.phase"; say "$1"; }
field() { python3 -c 'import json,sys; print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))' "${DIR}/pending.json" "$1"; }

# Everything that is the box's own stays: no system upgrade, WiFi left as it is,
# slimming only where it was applied, and the owner of the drives.
install_from() {
    local owner slim=1
    owner="$(python3 "${INSTALL_DIR}/scripts/_yaml_edit.py" get paths.owner 2>/dev/null || true)"
    grep -qs "SAFYDO os_slim begin" /boot/firmware/config.txt /boot/config.txt || slim=0
    env SUDO_USER="${owner:-root}" SKIP_WIFI_TUNING=1 SLIM="$slim" DEBIAN_FRONTEND=noninteractive \
        bash "$1/install.sh" --self-update >> "$LOG" 2>&1
}

# The backend says which version it runs; nginx serves the page (401: web login).
healthy() {
    local want="$1" deadline=$((SECONDS + HEALTH_S)) code
    while (( SECONDS < deadline )); do
        if curl -fsS --max-time 5 "${API}/api/health" 2>/dev/null | grep -qF "\"version\":\"${want}\""; then
            code="$(curl -s -o /dev/null -w '%{http_code}' --max-time 5 http://127.0.0.1/ || true)"
            [[ "$code" == 200 || "$code" == 401 ]] \
                && { [[ "$MPV" != True ]] || systemctl is-active --quiet audio-player-mpv.service; } && return 0
        fi
        sleep 2
    done
    return 1
}

finish() {  # ok|back|broken
    local reboot=false
    [[ -e "${RUN_DIR}/reboot_required" ]] && reboot=true
    python3 - "$1" "$VERSION" "$FROM" "$reboot" "$DIR" <<'PY'
import json, os, sys, time
result, version, old, reboot, folder = sys.argv[1:]
tmp = f"{folder}/last.part"
with open(tmp, "w") as fh:
    json.dump({"result": result, "version": version, "from": old, "reboot": reboot == "true", "at": int(time.time())}, fh)
    fh.flush()
    os.fsync(fh.fileno())
os.replace(tmp, f"{folder}/last.json")
PY
    rm -f "${DIR}/pending.json" "${DIR}/tries" "${DIR}/going-back" "${RUN_DIR}/update.phase"
    sync
    rm -rf "${DIR}/new"
}

# install.sh brings the sound back itself, but only if it was there when it began:
# not after an interrupted or failed try. A no-op while something plays.
resume() {
    [[ "$PLAYING" == True ]] || return 0
    curl -fsS --max-time 60 -X POST "${API}/api/play/resume?auto=1" >> "$LOG" 2>&1 || say "could not resume playback"
}

VERSION="$(field version)"
FROM="$(field from)"
MPV="$(field mpv)"
PLAYING="$(field playing)"
tries=$(( $(cat "${DIR}/tries" 2>/dev/null || echo 0) + 1 ))
echo "$tries" > "${DIR}/tries"
sync
(( tries == 1 )) && : > "$LOG"

if [[ ! -e "${DIR}/going-back" ]] && (( tries <= MAX_TRIES )); then
    phase "installing"
    say "${FROM:-?} -> ${VERSION} (try ${tries})"
    if install_from "${DIR}/new"; then
        phase "checking"
        if healthy "$VERSION"; then
            say "running ${VERSION}"
            (( tries == 1 )) || resume
            finish ok
            exit 0
        fi
        say "the player did not come up with ${VERSION}"
    else
        say "the installer failed"
    fi
fi

: > "${DIR}/going-back"
sync
phase "going back"
install_from "${DIR}/previous" || say "the installer reported a problem"
if healthy "$FROM"; then
    say "back on ${FROM}"
    resume
    finish back
    exit 0
fi
say "the player is not answering after going back"
finish broken
exit 1
