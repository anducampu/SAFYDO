#!/usr/bin/env python3
"""yt-dlp for mpv's ytdl_hook, with YouTube's answer tried before mpv gets it.

About one address in seven that YouTube hands out is dead from the start: the
audio server answers 403 to every request for the whole file, while asking YouTube again
gives one that works (measured on both boards, 2026-12-24). mpv only asks once,
so those plays failed. Here the address is tried first and a refused one is
asked for again. Anything that isn't a single YouTube item goes straight to
yt-dlp, and so does the answer: this never changes it.

mpv_daemon.sh points ytdl_hook here. Arguments and output are yt-dlp's.
"""

from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import urllib.error
import urllib.request
from urllib.parse import urlparse

YTDLP = "/usr/local/bin/yt-dlp"
TRIES = 4
CHECK_TIMEOUT_S = 6


def _is(host_of: str, *suffixes: str) -> bool:
    try:
        host = (urlparse(host_of).hostname or "").lower()
    except ValueError:
        return False
    return any(host == s or host.endswith("." + s) for s in suffixes)


def addresses(answer: str) -> list[tuple[str, dict]]:
    """(url, headers) of the audio files mpv would open; none for playlists and
    live streams (HLS), whose addresses are playlists of their own."""
    try:
        info = json.loads(answer)
    except ValueError:
        return []
    if not isinstance(info, dict):
        return []
    picked = info.get("requested_formats") or [info]
    out = []
    for fmt in picked:
        url = fmt.get("url") if isinstance(fmt, dict) else None
        if isinstance(url, str) and fmt.get("protocol") in ("https", "http") and _is(url, "googlevideo.com"):
            headers = fmt.get("http_headers")
            out.append((url, headers if isinstance(headers, dict) else {}))
    return out


def refused(url: str, headers: dict) -> bool:
    """True only for a clear 403. No network, a timeout or anything else is for
    mpv to deal with: it knows how to reconnect.

    Asks for the whole file like mpv does (and hangs up after the headers):
    these addresses do answer 206 to a small piece."""
    try:
        request = urllib.request.Request(url, headers={**headers, "Range": "bytes=0-"})
        with urllib.request.urlopen(request, timeout=CHECK_TIMEOUT_S):
            return False
    except urllib.error.HTTPError as exc:
        return exc.code == 403
    except (OSError, ValueError):
        return False


def _die_with_parent() -> None:
    # mpv kills this script when the user picks something else meanwhile.
    ctypes.CDLL(None).prctl(1, signal.SIGKILL)


def run(args: list[str]) -> int:
    result = None
    for attempt in range(1, TRIES + 1):
        again = subprocess.run([YTDLP, *args], stdout=subprocess.PIPE, preexec_fn=_die_with_parent)
        if again.returncode != 0 and result is not None:
            break  # asking again failed: hand over the answer we have
        result = again
        text = result.stdout.decode("utf-8", "replace")
        if result.returncode != 0 or not any(refused(u, h) for u, h in addresses(text)):
            break
        print(f"YouTube gave a dead address (403), try {attempt} of {TRIES}", file=sys.stderr, flush=True)
    sys.stdout.buffer.write(result.stdout)
    sys.stdout.buffer.flush()
    return result.returncode


def main() -> int:
    args = sys.argv[1:]
    if not args or not _is(args[-1], "youtube.com", "youtu.be"):
        os.execv(YTDLP, [YTDLP, *args])
    return run(args)


if __name__ == "__main__":
    sys.exit(main())
