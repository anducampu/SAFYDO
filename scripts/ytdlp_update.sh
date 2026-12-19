#!/usr/bin/env bash
# Weekly yt-dlp upgrade (audio-player-ytdlp-update.timer). YouTube changes
# break yt-dlp every few weeks and the fix ships as a release.
#   venv (/opt/yt-dlp, from install.sh): pip upgrade, keeping curl_cffi
#   zipapp fallback:                     yt-dlp -U
set -euo pipefail
VENV=/opt/yt-dlp
if [[ -x "${VENV}/bin/pip" ]]; then
    # --prefer-binary: os_slim.sh removes the compiler, so a dependency release
    # piwheels has not built yet must not make pip try to compile it (and fail
    # the whole upgrade); the previous wheel is taken instead.
    exec "${VENV}/bin/pip" install -q --disable-pip-version-check --prefer-binary --upgrade 'yt-dlp[default,curl-cffi]'
fi
exec /usr/local/bin/yt-dlp -U
