#!/usr/bin/env bash
# Restarts the player after a restore was set up (backend/services/backup.py),
# as a transient unit of its own. The backend applies the restore while it
# starts; mpv reads its options from player.yaml, so it comes second.
# $1: "playing" to go on with what was playing.
set -uo pipefail

API="http://127.0.0.1:8000"
sleep 1  # let the answer reach the browser
systemctl restart audio-player-backend.service
for _ in $(seq 60); do
    curl -fsS --max-time 2 "${API}/api/health" >/dev/null 2>&1 && break
    sleep 1
done
systemctl restart audio-player-mpv.service
if [[ "${1:-}" == "playing" ]]; then
    curl -fsS --max-time 60 -X POST "${API}/api/play/resume?auto=1" || echo "could not resume playback"
fi
