"""Cover art of what is playing: inside a music file, beside it, or a web link's
thumbnail, as a small PNG.

Nothing here runs by itself. The only caller today is the Inky pHAT card
(main.py `_inky_card`), so with the e-paper off no file is opened and nothing is
downloaded. It knows nothing about the e-paper though, so the web UI can use it.

ffmpeg does the decoding, in a process of its own with a time and memory limit,
told which formats to expect: the files and thumbnails come from others. The
result (at most SIDE px) lives in RAM; the newest KEEP are kept.
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
from pathlib import Path

CACHE_DIR = Path("/run/audio-player/covers")
KEEP = 12
SIDE = 320
MAX_BYTES = 12_000_000        # a picture beside the music
MAX_THUMB_BYTES = 3_000_000
TIMEOUT_S = 15
MEMORY = 512 * 1024 * 1024
BESIDE = ("cover", "folder", "front", "album", "albumart", "albumartlarge")
MUSIC_FORMATS = "mp3,flac,mov,ogg,asf,aiff,wav,matroska,ape,wv,aac,dsf"
IMAGE_FORMATS = "jpeg_pipe,png_pipe,webp_pipe,gif,bmp_pipe"


def _ffmpeg(source: list[str], data: bytes | None, side: int = SIDE) -> bytes | None:
    scale = f"scale=w='min({side},iw)':h='min({side},ih)':force_original_aspect_ratio=decrease"
    try:
        proc = subprocess.run(
            ["prlimit", f"--as={MEMORY}", "nice", "-n", "10", "ffmpeg", "-v", "error", "-threads", "1",
             *source, "-map", "0:v:0", "-frames:v", "1", "-vf", scale, "-threads", "1",
             "-c:v", "png", "-f", "image2pipe", "pipe:1"],
            input=data, stdin=subprocess.DEVNULL if data is None else None,
            capture_output=True, timeout=TIMEOUT_S, check=False,
        )
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.stdout.startswith(b"\x89PNG") else None


def _from_image(data: bytes, side: int = SIDE) -> bytes | None:
    return _ffmpeg(["-protocol_whitelist", "pipe", "-format_whitelist", IMAGE_FORMATS, "-i", "pipe:0"], data, side)


def smaller(data: bytes, side: int) -> bytes | None:
    """A picture as a PNG of at most `side` px, or None if that didn't work."""
    return _from_image(data, side)


def _cached(key: str, make) -> Path | None:
    """make() -> PNG bytes or None. "None" isn't remembered: it may have been
    the network or a slow stick, and the card asks once per refresh."""
    path = CACHE_DIR / f"{hashlib.sha1(key.encode('utf-8', 'surrogateescape')).hexdigest()[:20]}.png"
    if not path.is_file():
        png = make()
        if not png:
            return None
        CACHE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".part")
        tmp.write_bytes(png)
        os.replace(tmp, path)
        files = sorted(CACHE_DIR.glob("*.png"), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[KEEP:]:
            old.unlink(missing_ok=True)
    return path


def _beside(folder: Path) -> bytes | None:
    """cover.jpg and the like in the file's own folder. A plain file only: a link
    on a stick could point anywhere, and the backend is root."""
    try:
        with os.scandir(folder) as entries:
            found = {
                e.name.lower(): e.path for e in entries
                if e.name.lower().endswith((".jpg", ".jpeg", ".png")) and e.is_file(follow_symlinks=False)
            }
        for stem in BESIDE:
            for ext in (".jpg", ".jpeg", ".png"):
                path = found.get(stem + ext)
                if not path:
                    continue
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                with os.fdopen(fd, "rb") as fh:
                    st = os.fstat(fh.fileno())
                    if stat.S_ISREG(st.st_mode) and st.st_size <= MAX_BYTES:
                        return fh.read(MAX_BYTES)
    except OSError:
        pass
    return None


def for_file(path: str) -> Path | None:
    """The picture inside a music file, else one beside it."""
    real = os.path.realpath(path)  # a non-UTF-8 name plays through a link in /run
    try:
        st = os.stat(real)
    except OSError:
        return None
    if not stat.S_ISREG(st.st_mode):
        return None

    def make() -> bytes | None:
        inside = _ffmpeg(
            ["-protocol_whitelist", "file", "-format_whitelist", MUSIC_FORMATS, "-i", f"file:{real}"], None
        )
        if inside:
            return inside
        data = _beside(Path(real).parent)
        return _from_image(data) if data else None

    return _cached(f"file:{real}:{st.st_mtime_ns}:{st.st_size}", make)


def for_thumbnail(url: str | None) -> Path | None:
    """A web link's thumbnail, from public addresses only (the address comes from
    the video site's answer)."""
    if not url or not url.startswith(("http://", "https://")):
        return None
    from backend.services import station_lookup

    def make() -> bytes | None:
        try:
            r = station_lookup._open(
                url, public_only=True, max_bytes=MAX_THUMB_BYTES, body_if=lambda r: r.ctype.startswith("image/")
            )
        except (OSError, ValueError):
            return None
        if r is None or r.status >= 400 or not r.ctype.startswith("image/"):
            return None
        return _from_image(r.body)

    return _cached(f"url:{url}", make)
