#!/usr/bin/env bash
# Codec Zero capture (line in or onboard mic, routed by the backend's mixer
# settings) into the FIFO mpv plays: ExecStart of audio-player-codec-capture.
# Raw S16 stereo, the format raw_pcm_options() tells mpv to expect, at the rate
# the backend wrote to codec_rate (the rate codec_tap.py plays at when all
# outputs play together: the codec runs one clock both ways), else 48 kHz.
# plughw: ALSA converts the sample format when the hardware asks for another.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

FIFO="${RUN_DIR}/codec.fifo"
CARD="$(codec_zero_card)" || die "no Codec Zero found"
[[ -p "$FIFO" ]] || { rm -f "$FIFO"; mkfifo -m 600 "$FIFO"; }
RATE="$(cat "${RUN_DIR}/codec_rate" 2>/dev/null || true)"
[[ "$RATE" =~ ^(32000|44100|48000|88200|96000)$ ]] || RATE=48000
# codec_meter.py opens the FIFO, then runs arecord and passes every byte on,
# measuring it for the UI's input meters (/run/audio-player/codec_level.json).
exec /usr/bin/python3 -I "${SCRIPT_DIR}/codec_meter.py" "$FIFO" "${RUN_DIR}/codec_level.json" -- \
    arecord -q -D "plughw:CARD=${CARD},DEV=0" -f S16_LE -r "$RATE" -c 2 -t raw
