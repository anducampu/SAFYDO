#!/bin/sh
# librespot runs this for every event (audio-player-spotify.service) and gives
# the details in the environment: one line for backend/services/cast.py.
# When a receiver stops, for whatever reason, systemd runs it with "gone KIND":
# a phone that was playing is gone too.
DIR=/run/audio-player/cast
say() { timeout 2 tee "$DIR/$1.events" >/dev/null; }  # dropped when nobody listens
case "${1:-}:${2:-}" in
    gone:airplay)  # ssnc pend, as shairport-sync says it
        echo '<item><type>73736e63</type><code>70656e64</code><length>0</length></item>' | say airplay
        exit 0 ;;
    gone:spotify) PLAYER_EVENT=stopped ;;
esac
case "$PLAYER_EVENT" in
    track_changed | playing | paused | stopped | session_disconnected) ;;
    *) exit 0 ;;
esac
clean() { printf '%s' "$1" | tr '\n\037' ', ' | head -c 600; }
line="$PLAYER_EVENT$(printf '\037')$(clean "$NAME")$(printf '\037')$(clean "${ARTISTS:-$SHOW_NAME}")"
printf '%s\n' "$line" | say spotify
