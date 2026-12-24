#!/usr/bin/env bash
# mpv idle daemon with JSON IPC for Phase 2+ control
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
# shellcheck source=scripts/_common.sh
source "${SCRIPT_DIR}/_common.sh"

require_cmd mpv

# Where the sound goes:
#   Bluetooth speaker            -> its A2DP output
#   speaker + FM TX on           -> the same output through ALSA's safydo_fmtx tap,
#                                   which copies it to the transmitter (fmtx_tap.py)
#   FM TX on, no speaker         -> safydo_fmtx_alone: the same tap in front of the
#                                   snd-aloop loopback card, which keeps the time;
#                                   fixed 48 kHz S16 so the transmitter never restarts
#                                   for a track's rate (no waiting for a speaker)
#   wired output (Codec Zero,    -> with a Bluetooth speaker connected (and
#     USB sound card)               outputs.together on): the speaker through ALSA's
#     + Bluetooth speaker           safydo_multi tap, which copies it to the wired
#                                   cards (codec_tap.py), late by outputs.wired_delay_ms
#   one wired output, no speaker -> that card alone. The backend moves mpv when
#                                   the speaker or a card comes or goes (outputs.py).
#   several, or one + FM TX      -> safydo_wired: the loopback card keeps the time,
#                                   codec_tap.py plays to each (and to the transmitter)
#   Bluetooth off, no FM TX      -> null, so the UI and the API keep answering
# One audio output in every case. fmtx.path tells the backend which one.
FMTX_FIFO="${RUN_DIR}/fmtx.fifo"
fm_only_args() {
    /usr/sbin/modprobe snd-aloop 2>/dev/null || true
    AUDIO_ARGS=(--audio-device=alsa/safydo_fmtx_alone
                --audio-samplerate=48000 --audio-format=s16 --audio-channels=stereo)
    AUDIO_DEV="FM transmitter only"
    echo alone > "${RUN_DIR}/fmtx.path"
}
mkdir -p "$RUN_DIR"
FMTX=false
if fmtx_on; then
    FMTX=true
    [[ -p "$FMTX_FIFO" ]] || { rm -f "$FMTX_FIFO"; mkfifo -m 600 "$FMTX_FIFO"; }
fi

WIRED=false
ASOUND_CARDS="$(cat /proc/asound/cards 2>/dev/null || true)"
if AUDIO_DEV="$(wired_outputs prepare)" && [[ -n "$AUDIO_DEV" ]]; then
    WIRED=true
    MAC=""
    write_codec_tap_target
    # The transmitter, if on, is one of codec_tap.py's cards.
    if $FMTX; then echo tap > "${RUN_DIR}/fmtx.path"; fi
    if outputs_together && ! bt_switched_off; then
        BT_MAC="$(primary_mac || true)"
        if [[ -n "$BT_MAC" ]] && bt_device_connected "$BT_MAC"; then
            AUDIO_DEV="$(multi_mpv_audio_device "$BT_MAC")"
        fi
    fi
    AUDIO_ARGS=(--audio-device="${AUDIO_DEV}")
    # A fixed rate for the USB card: mpv converts, not ALSA (wired.py forced_rate).
    if [[ "$AUDIO_DEV" =~ ,RATE=([0-9]+) ]]; then
        AUDIO_ARGS+=(--audio-samplerate="${BASH_REMATCH[1]}")
    fi
elif bt_switched_off; then
    MAC=""
    if $FMTX; then
        fm_only_args
    else
        AUDIO_ARGS=(--ao=null)
        AUDIO_DEV="null (Bluetooth off)"
    fi
else
    MAC="$(primary_mac || true)"
    if $FMTX && { [[ -z "$MAC" ]] || ! bt_device_connected "$MAC"; }; then
        # The transmitter is the output until a speaker connects; the
        # autoconnect restarts mpv then, which lands in the tap below.
        fm_only_args
    else
        [[ -n "$MAC" ]] || die "bluetooth.primary_mac not set — pair a device first"

        # Wait for audio-player-bt-autoconnect (avoid racing bt_connect / killall bluetoothctl)
        if ! bt_device_connected "$MAC"; then
            log "BT not connected — waiting for autoconnect (up to 120s)"
            wait=0
            while [[ $wait -lt 120 ]]; do
                if bt_device_connected "$MAC"; then
                    break
                fi
                # A sound card that came up late at boot, or was just plugged in.
                if [[ "$(cat /proc/asound/cards 2>/dev/null || true)" != "$ASOUND_CARDS" ]]; then
                    exec "${BASH_SOURCE[0]}"
                fi
                sleep 5
                wait=$((wait + 5))
            done
        fi
        bt_device_connected "$MAC" || die "BT not connected after 120s — power on speaker and retry"

        if $FMTX; then
            AUDIO_DEV="$(fmtx_mpv_audio_device "$MAC")"
            echo tap > "${RUN_DIR}/fmtx.path"
        else
            AUDIO_DEV="$(bt_mpv_audio_device "$MAC")"
        fi
        AUDIO_ARGS=(--audio-device="${AUDIO_DEV}")
    fi
fi
VOLUME="$(cfg_get audio.volume 2>/dev/null || echo 80)"
# A wired output on: mpv's volume is the main volume for every output, kept
# apart from audio.volume (a speaker's own level while it follows the speaker,
# which as an mpv level would leave the wired side next to silent).
if $WIRED; then
    VOLUME="$(cfg_get outputs.wired_volume 2>/dev/null || true)"
    [[ "$VOLUME" =~ ^[0-9]+$ ]] && (( VOLUME <= 100 )) || VOLUME=60
fi
# Full level only for a speaker that has taken over the volume (the backend sets
# this after checking). Any other speaker gets the saved level, not a blast.
# (A real MAC: with none, an empty key would match and a wired output start at 100 %.)
if [[ -n "$MAC" && "$(cfg_get audio.volume_follow_hardware 2>/dev/null)" =~ ^([Tt]rue|1|yes)$ \
      && "$(cfg_get audio.speaker_volume_mac 2>/dev/null)" == "$MAC" ]]; then
    VOLUME=100
fi
# FM transmitter on (any route): full level. Its copy is taken after mpv, so
# mpv's volume would be the FM level too; FM TX -> Input volume sets that, and
# the backend puts the main volume on each other output (main_volume.py).
[[ "${AUDIO_DEV}" == "FM transmitter only" || -e "${RUN_DIR}/fmtx_on" ]] && VOLUME=100
SOCKET="${RUN_DIR}/mpv.sock"

rm -f "$SOCKET"

log "Starting mpv IPC → ${AUDIO_DEV} (socket ${SOCKET})"

# Web links (YouTube, SoundCloud, ...) go through mpv's ytdl_hook. Pin the
# self-updating yt-dlp from install.sh's install_ytdlp(): the Debian package in
# /usr/bin falls behind YouTube within weeks. Audio only — --no-video still
# downloads a muxed video track, so ask yt-dlp for an audio format up front.
YTDL_OPTS=(--ytdl-format=bestaudio/best)
# ytdl_checked.py is that yt-dlp, asking again when YouTube hands out a dead
# address (403).
YTDL_EXE="$INSTALL_DIR/scripts/ytdl_checked.py"
[[ -x "$YTDL_EXE" ]] || YTDL_EXE=/usr/local/bin/yt-dlp
[[ -x /usr/local/bin/yt-dlp ]] && YTDL_OPTS+=("--script-opts=ytdl_hook-ytdl_path=$YTDL_EXE")

# Online-stream tuning (Settings -> Streams): cache, rebuffer, timeout, user
# agent, reconnect, output buffer. One source of truth with the backend, which
# applies the same values live. The fallback is the tuning this script had
# hard-coded, so a broken Python or config never stops mpv from starting.
mapfile -t STREAM_OPTS < <(cd "$INSTALL_DIR" && python3 -m backend.services.stream_settings flags 2>/dev/null)
if (( ${#STREAM_OPTS[@]} == 0 )); then
    STREAM_OPTS=(
        --network-timeout=30
        --demuxer-lavf-o=reconnect=1,reconnect_streamed=1,reconnect_delay_max=10
        --audio-buffer=0.5
        --alsa-buffer-time=500000
        --alsa-periods=20
        --cache-secs=60
    )
fi

# Why the defaults (backend/services/stream_settings.py): reconnect makes
#   ffmpeg re-open a dropped ICY/HTTP stream instead of erroring out (WiFi
#   shares the Zero 2W's single 2.4 GHz radio with A2DP, so brief stalls are
#   normal); audio-buffer 0.5 s absorbs scheduler/BT hiccups (0.2 s caused
#   "Audio device underrun detected" bursts on bluealsa), and alsa-buffer-time
#   puts that whole 0.5 s in the device buffer: mpv's default of 100 ms there
#   ran dry after every short Bluetooth stall (2026-11-24, see stream_settings).

# Allocator: jemalloc, when installed (MPV_JEMALLOC=0 opts out). mpv's demuxer
# cache is millions of ~0.4-1 KB packets on glibc's main heap, and glibc only
# gives memory back from the top of the heap. After a long or high-bitrate
# stream the freed cache stayed in mpv: 2026-11-20 on the 3 A+ the heap held
# 320 MB (296 MB of it in zram swap) while the live cache was 5 MB, leaving
# 42 MB available. A malloc_trim(0) through gdb dropped it to 56 MB of swap
# and 252 MB available, so it was free memory that was never returned.
# jemalloc purges unused pages after the decay time. narenas:2 keeps the
# per-arena overhead down on a 4-core 512 MB board; muzzy_decay 0 skips the
# MADV_FREE stage, so the kernel sees the memory as free immediately.
if [[ "${MPV_JEMALLOC:-1}" != "0" ]]; then
    JEMALLOC="$(PATH="${PATH}:/usr/sbin:/sbin" ldconfig -p 2>/dev/null | awk '/libjemalloc\.so\.2 /{print $NF; exit}')"
    if [[ -n "$JEMALLOC" && -r "$JEMALLOC" ]]; then
        export LD_PRELOAD="${JEMALLOC}${LD_PRELOAD:+:${LD_PRELOAD}}"
        export MALLOC_CONF="${MALLOC_CONF:-narenas:2,dirty_decay_ms:5000,muzzy_decay_ms:0}"
    fi
fi

# Headless trims (measured on the 3 A+ 2026-11-20, mpv 0.40):
#   --quiet  drops the terminal status line, which reached the journal at
#            ~800 lines/min (journald ~1 % CPU and steady churn of the in-RAM
#            journal). Warnings and errors (underruns, failed opens) still log.
#   built-in scripts that only serve a screen or keyboard: the OSC alone kept a
#            Lua thread at ~1.5 %; all of them together cost ~2 % CPU and 6 MB.
#            ytdl_hook stays (web links need it).
# Each flag is passed only if this mpv knows it: an unknown option stops mpv
# from starting, and Bookworm's 0.35 (Zero 2W) lacks the newer load-* ones.
# Cached in tmpfs per mpv binary: --list-options alone took ~1 s on the Zero 2W
# on every start (each output change or speaker reconnect restarts mpv).
_mpv_bin="$(command -v mpv)"
_opts_cache="/run/audio-player/mpv-options.$(stat -c %Y "$_mpv_bin" 2>/dev/null || echo 0)"
if [[ -s "$_opts_cache" ]]; then
    MPV_OPTS_KNOWN="$(<"$_opts_cache")"
else
    MPV_OPTS_KNOWN="$(mpv --list-options 2>/dev/null | awk '{print $1}')"
    if [[ -n "$MPV_OPTS_KNOWN" ]] && mkdir -p /run/audio-player 2>/dev/null; then
        rm -f /run/audio-player/mpv-options.* 2>/dev/null
        printf '%s\n' "$MPV_OPTS_KNOWN" > "$_opts_cache.tmp" 2>/dev/null && mv -f "$_opts_cache.tmp" "$_opts_cache"
    fi
fi
HEADLESS_OPTS=()
for opt in --quiet --osc=no --load-stats-overlay=no --load-console=no \
           --load-select=no --load-commands=no --load-positioning=no \
           --load-auto-profiles=no; do
    grep -qxF -- "${opt%%=*}" <<<"$MPV_OPTS_KNOWN" && HEADLESS_OPTS+=("$opt")
done

# --demuxer-donate-buffer=no: mpv's default lets the back buffer borrow the
#   unused part of the 50 MB forward buffer. On a live stream the forward side
#   never fills, so the rewind window grew past the budget player.apply_rewind
#   sets (2026-11-20: 28 MB held = 34 min against an 8.2 MB / 10 min budget on a
#   48 kbps station), up to ~58 MB. Off, the back buffer is exactly the budget.
exec mpv \
    --no-video \
    --idle=yes \
    --keep-open=yes \
    --input-ipc-server="${SOCKET}" \
    "${AUDIO_ARGS[@]}" \
    --volume="${VOLUME}" \
    --cache=yes \
    --demuxer-max-bytes=50M \
    --demuxer-donate-buffer=no \
    --audio-display=no \
    "${STREAM_OPTS[@]}" \
    "${HEADLESS_OPTS[@]}" \
    "${YTDL_OPTS[@]}"
