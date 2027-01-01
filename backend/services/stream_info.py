"""What a station actually sends: codec, bitrate and sample rate.

Reads a few seconds of the stream and hands the bytes to ffprobe on stdin.
ffprobe never opens the address itself, so redirects, playlists and HLS
segments all pass station_lookup's address guard like every other fetch here.

Directory and icy-br figures are what the station *says*; the bitrate here is
measured from the packets, and a declared figure is only used when it agrees
(VBR) or when nothing could be measured.
"""

from __future__ import annotations

import http.client
import json
import re
import shutil
import socket
import subprocess
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor

from backend.services import station_lookup as lookup

FIELDS = ("codec", "bitrate", "sample_rate")

READ_BYTES = 96 * 1024
READ_SECONDS = 5.0
MAX_PACKETS = 500  # ~6-13 s of audio; bounds ffprobe's output whatever it is fed
MAX_DEPTH = 4  # playlist -> HLS master -> variant -> segment
STANDARD_KBPS = (
    8, 16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 144, 160, 192, 224, 256, 320,
)
LOSSLESS = {"FLAC", "ALAC"}
CODEC_NAMES = {
    "mp3": "MP3", "mp3float": "MP3", "mp2": "MP2", "aac": "AAC", "aac_latm": "AAC",
    "opus": "OPUS", "vorbis": "VORBIS", "flac": "FLAC", "alac": "ALAC", "ac3": "AC-3", "eac3": "E-AC-3",
}
CODEC_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9 ._+-]{0,15}$")

# One ffprobe at a time: the board is usually playing while this runs.
_ffprobe_slot = threading.BoundedSemaphore(1)


def clean(data: dict) -> dict:
    """The valid audio fields of [data], for storing with a station."""
    out: dict = {}
    codec = str(data.get("codec") or "").strip()
    if CODEC_RE.match(codec):
        out["codec"] = codec
    for key, low, high in (("bitrate", 1, 20_000), ("sample_rate", 4_000, 768_000)):
        try:
            value = int(data.get(key) or 0)
        except (TypeError, ValueError, OverflowError):
            continue
        if low <= value <= high:
            out[key] = value
    return out


# ---- fetching ---------------------------------------------------------------


class _Chunk:
    def __init__(self, url: str, ctype: str, body: bytes, icy_br: int | None) -> None:
        self.url, self.ctype, self.body, self.icy_br = url, ctype, body, icy_br


def _strip_metadata(body: bytes, metaint: int) -> bytes:
    """Removes the ICY titles a server mixes into the audio every [metaint] bytes."""
    out, pos = bytearray(), 0
    while pos < len(body):
        out += body[pos : pos + metaint]
        pos += metaint
        if pos < len(body):
            pos += 1 + body[pos] * 16
    return bytes(out)


def _grab(
    url: str, public_only: bool, max_bytes: int = READ_BYTES, seconds: float = READ_SECONDS, agent: str | None = None
) -> _Chunk | None:
    """The first [max_bytes] of [url], or what arrives within [seconds]."""
    if not lookup.host_allowed(url, public_only):
        return None
    opener = urllib.request.build_opener(lookup._Redirects(public_only))
    req = urllib.request.Request(url, headers={"User-Agent": agent or lookup._ua_for(url), "Icy-MetaData": "1"})
    try:
        with opener.open(req, timeout=lookup.TIMEOUT) as r:
            return _chunk(r.geturl(), r.headers, _read(r.read1, max_bytes, seconds))
    except http.client.BadStatusLine as exc:
        return _grab_icy(url, public_only, max_bytes, seconds, agent) if "ICY 200" in str(exc) else None
    except (OSError, ValueError, http.client.HTTPException):
        return None


def _read(recv, max_bytes: int, seconds: float = READ_SECONDS) -> bytes:
    body, deadline = bytearray(), time.monotonic() + seconds
    while len(body) < max_bytes and time.monotonic() < deadline:
        try:
            part = recv(max_bytes - len(body))
        except (OSError, http.client.HTTPException):
            break  # keep what already arrived
        if not part:
            break
        body += part
    return bytes(body)


def _chunk(url: str, headers, body: bytes) -> _Chunk:
    metaint = (headers.get("icy-metaint") or "").strip()
    if metaint.isascii() and metaint.isdigit() and int(metaint) > 0:
        body = _strip_metadata(body, int(metaint))
    ctype = (headers.get("Content-Type") or "").lower().split(";", 1)[0].strip()
    return _Chunk(url, ctype, body, _declared_kbps(headers.get("icy-br")))


def _grab_icy(
    url: str, public_only: bool, max_bytes: int, seconds: float = READ_SECONDS, agent: str | None = None
) -> _Chunk | None:
    """Shoutcast v1 answers "ICY 200 OK", which Python's HTTP client refuses.
    Connects to the very address that was checked and follows nothing."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname:
        return None
    infos = socket.getaddrinfo(parts.hostname, parts.port or 80, proto=socket.IPPROTO_TCP)
    if not infos or not all(lookup.address_allowed(i[4][0], public_only) for i in infos):
        return None
    target = urllib.parse.quote(parts.path or "/", safe="/%:;=@,~!$&'()*+") + (
        "?" + urllib.parse.quote(parts.query, safe="/%:;=@,~!$&'()*+?") if parts.query else ""
    )
    request = (
        f"GET {target} HTTP/1.0\r\nHost: {parts.netloc.rpartition('@')[2]}\r\n"
        f"User-Agent: {agent or lookup._ua_for(url)}\r\nIcy-MetaData: 1\r\n\r\n"
    )
    with socket.create_connection(infos[0][4][:2], timeout=lookup.TIMEOUT) as sock:
        sock.sendall(request.encode("ascii", "ignore"))
        raw = _read(sock.recv, max_bytes + 8192, seconds)
    head, sep, body = raw.partition(b"\r\n\r\n")
    if not sep or not head.startswith(b"ICY 200"):
        return None
    headers = http.client.HTTPMessage()
    for line in head.decode("latin-1").split("\r\n")[1:]:
        name, colon, value = line.partition(":")
        if colon:
            headers[name.strip()] = value.strip()
    return _chunk(url, headers, body)


def _declared_kbps(raw: str | None) -> int | None:
    first = (raw or "").split(",", 1)[0].strip()
    value = int(first) if first.isascii() and first.isdigit() else 0
    if value >= 10_000:
        value //= 1000
    return value or None


# ---- ffprobe ----------------------------------------------------------------


def _ffprobe(audio: bytes) -> dict | None:
    """{"codec", "sample_rate", "kbps" measured} of the start of a stream."""
    binary = shutil.which("ffprobe")
    if not binary:
        return None
    cmd = [
        "nice", "-n", "10", binary, "-v", "quiet", "-of", "json",
        "-show_entries",
        "stream=codec_type,codec_name,profile,sample_rate:packet=size,duration_time",
        "-select_streams", "a:0", "-read_intervals", f"%+#{MAX_PACKETS}",
        # pipe only: a crafted playlist in the data must not make it open anything.
        "-protocol_whitelist", "pipe", "-i", "pipe:0",
    ]
    try:
        with _ffprobe_slot:
            run = subprocess.run(cmd, input=audio, capture_output=True, timeout=25, check=False)
        data = json.loads(run.stdout.decode("utf-8", "replace") or "{}")
    except (OSError, ValueError, subprocess.SubprocessError):
        return None
    stream = next((s for s in data.get("streams") or [] if s.get("codec_type") == "audio"), None)
    if not stream or not str(stream.get("sample_rate") or "").isdigit() or int(stream["sample_rate"]) <= 0:
        return None
    name = str(stream.get("codec_name") or "")
    codec = CODEC_NAMES.get(name) or ("PCM" if name.startswith("pcm_") else name.upper()[:16])
    profile = str(stream.get("profile") or "").upper().replace(" ", "")
    if codec == "AAC" and profile.startswith("HE-AAC"):
        codec = "HE-AAC v2" if profile.endswith("V2") else "HE-AAC"
    size = seconds = 0.0
    for p in data.get("packets") or []:
        try:
            s, d = float(p["size"]), float(p["duration_time"])
        except (KeyError, TypeError, ValueError):
            continue
        if d > 0:
            size, seconds = size + s, seconds + d
    return {
        "codec": codec,
        "sample_rate": int(stream["sample_rate"]),
        "kbps": size * 8 / seconds / 1000 if seconds >= 0.3 else None,
    }


def pick_bitrate(codec: str, measured: float | None, declared: int | None) -> int | None:
    if not measured:
        return declared
    if codec in LOSSLESS or codec == "PCM":
        return round(measured)
    nearest = min(STANDARD_KBPS, key=lambda k: abs(k - measured))
    # MP3 and AAC radio is nearly always constant; Vorbis and Opus vary, so there
    # a few seconds landing near a round figure prove nothing.
    if codec not in ("VORBIS", "OPUS") and abs(nearest - measured) <= nearest * 0.02:
        return nearest
    if declared and abs(declared - measured) <= declared * 0.25:
        return declared
    return nearest if abs(nearest - measured) <= nearest * 0.1 else round(measured)


# ---- playlists --------------------------------------------------------------


def _hls_attr(line: str, name: str) -> str:
    m = re.search(rf'[:,]{name}=("[^"]*"|[^,]*)', line)
    return m.group(1).strip('"') if m else ""


def _hls(text: str, base: str, public_only: bool, depth: int) -> dict | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    variants = []
    for i, line in enumerate(lines):
        if line.startswith("#EXT-X-STREAM-INF:") and i + 1 < len(lines) and not lines[i + 1].startswith("#"):
            bandwidth = _hls_attr(line, "BANDWIDTH")
            variants.append((int(bandwidth) if bandwidth.isdigit() else 0, lines[i + 1], _hls_attr(line, "CODECS")))
    if variants:
        # The highest one, which is also what mpv plays by default.
        _, uri, codecs = max(variants, key=lambda v: v[0])
        info = _scan(urllib.parse.urljoin(base, uri), public_only, depth + 1)
        if info or "mp4a.40" not in codecs:
            return info
        he = {"mp4a.40.5": "HE-AAC", "mp4a.40.29": "HE-AAC v2"}
        return {"codec": next((v for k, v in he.items() if k in codecs.split(",")), "AAC"), "partial": True}
    init, init_uri, segment = b"", "", None
    for line in lines:
        if line.startswith("#EXT-X-KEY:") and _hls_attr(line, "METHOD") not in ("", "NONE"):
            return None  # encrypted
        if line.startswith("#EXT-X-MAP:"):
            init_uri = _hls_attr(line, "URI")
        elif not line.startswith("#"):
            segment = line
    if not segment:
        return None
    if init_uri:
        head = _grab(urllib.parse.urljoin(base, init_uri), public_only)
        init = head.body if head else b""
    # A whole segment: a fragmented MP4 cut short has no complete sample data.
    chunk = _grab(urllib.parse.urljoin(base, segment), public_only, max_bytes=1024 * 1024)
    found = _ffprobe(init + chunk.body) if chunk and chunk.body else None
    return _result(found, None) if found else None


def _result(found: dict, declared: int | None) -> dict:
    out = {"codec": found["codec"], "sample_rate": found["sample_rate"]}
    kbps = pick_bitrate(found["codec"], found["kbps"], declared)
    if kbps:
        out["bitrate"] = kbps
    return out


def _scan(url: str, public_only: bool, depth: int = 0) -> dict | None:
    if depth > MAX_DEPTH:
        return None
    chunk = _grab(url, public_only)
    if chunk is None:
        return None
    # Only a server that is certainly on the LAN may point into it (as with redirects).
    inner_public = public_only or not lookup.host_is_lan(chunk.url)
    head = chunk.body[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith(b"#extm3u") and b"#EXT-X-" in chunk.body:
        text = chunk.body.decode("utf-8", "replace")
        if len(chunk.body) >= READ_BYTES:
            text = text.rpartition("\n")[0]  # a long one, cut mid-line
        return _hls(text, chunk.url, inner_public, depth)
    if head.startswith((b"#extm3u", b"[playlist]", b"http://", b"https://")):
        target = lookup._parse_playlist(chunk.body.decode("utf-8", "replace"))
        return _scan(target, inner_public, depth + 1) if target else None
    if head.startswith((b"<!doctype", b"<html", b"<?xml")) or not chunk.body:
        return None
    found = _ffprobe(chunk.body)
    if found:
        return _result(found, chunk.icy_br)
    # ffprobe missing or stumped: the headers still say something.
    if not chunk.ctype.startswith("audio/"):
        return None
    out: dict = {"partial": True}
    codec = lookup._format_of(chunk.ctype, "")
    if codec and codec != "OGG":  # a container, not a codec
        out["codec"] = codec
    if chunk.icy_br:
        out["bitrate"] = chunk.icy_br
    return out if len(out) > 1 else None


HLS_SEGMENTS = 8


def audio_sample(
    url: str, seconds: float, max_bytes: int, agent: str, public_only: bool = False, depth: int = 0
) -> bytes | None:
    """[seconds] of a station as it is sent (still encoded). Playlists and HLS are
    followed by the same rules as in _scan."""
    chunk = _grab(url, public_only, max_bytes, seconds, agent) if depth <= MAX_DEPTH else None
    if chunk is None or not chunk.body:
        return None
    inner_public = public_only or not lookup.host_is_lan(chunk.url)
    head = chunk.body[:512].lstrip(b"\xef\xbb\xbf \t\r\n").lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml")):
        return None
    if not head.startswith((b"#extm3u", b"[playlist]", b"http://", b"https://")):
        return chunk.body
    text = chunk.body[: 1024 * 1024].decode("utf-8", "replace")

    def follow(uri: str) -> bytes | None:
        return audio_sample(urllib.parse.urljoin(chunk.url, uri), seconds, max_bytes, agent, inner_public, depth + 1)

    if "#EXT-X-" not in text:
        target = lookup._parse_playlist(text)
        return follow(target) if target else None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    variants = []
    for info, uri in zip(lines, lines[1:]):
        if info.startswith("#EXT-X-STREAM-INF:") and not uri.startswith("#"):
            bandwidth = _hls_attr(info, "BANDWIDTH")
            variants.append((int(bandwidth) if bandwidth.isdigit() else 0, uri))
    if variants:
        return follow(max(variants)[1])
    if any(x.startswith("#EXT-X-KEY:") and _hls_attr(x, "METHOD") not in ("", "NONE") for x in lines):
        return None  # encrypted
    maps = [_hls_attr(x, "URI") for x in lines if x.startswith("#EXT-X-MAP:")]
    body, deadline = bytearray(), time.monotonic() + seconds
    for uri in [*maps[-1:], *[x for x in lines if not x.startswith("#")][-HLS_SEGMENTS:]]:
        left = deadline - time.monotonic()
        if left <= 0 or len(body) >= max_bytes:
            break
        part = _grab(urllib.parse.urljoin(chunk.url, uri), inner_public, max_bytes - len(body), left, agent)
        if part:
            body += part.body
    return bytes(body) or None


def record_address(url: str, agent: str, public_only: bool = False, depth: int = 0) -> tuple[str, bool, bool] | None:
    """(address, is HLS, public only) of the audio behind a station: ffmpeg reads neither .pls
    nor .m3u, and of an HLS master the best variant is wanted, not the first.
    Public only: some step on the way was not on the LAN, so nothing after it may be."""
    on_lan = not public_only and lookup.host_is_lan(url)
    chunk = _grab(url, public_only, 2048, agent=agent) if depth <= MAX_DEPTH else None
    if chunk is None or not chunk.body:
        return None
    head = chunk.body.lstrip(b"\xef\xbb\xbf \t\r\n")[:512].lower()
    if head.startswith((b"<!doctype", b"<html", b"<?xml")):
        return None
    if not head.startswith((b"#extm3u", b"[playlist]", b"http://", b"https://")):
        return url, False, not (on_lan and lookup.host_is_lan(chunk.url))
    whole = _grab(url, public_only, 1024 * 1024, agent=agent)
    if whole is None:
        return None
    text = whole.body.decode("utf-8", "replace")
    inner_public = not (on_lan and lookup.host_is_lan(whole.url))
    if "#EXT-X-" not in text:
        target = lookup._parse_playlist(text)
        return record_address(target, agent, inner_public, depth + 1) if target else None
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    variants = []
    for info, uri in zip(lines, lines[1:]):
        if info.startswith("#EXT-X-STREAM-INF:") and not uri.startswith("#"):
            bandwidth = _hls_attr(info, "BANDWIDTH")
            variants.append((int(bandwidth) if bandwidth.isdigit() else 0, uri))
    if not variants:
        return whole.url, True, inner_public
    best = urllib.parse.urljoin(whole.url, max(variants)[1])
    return (best, True, inner_public or not lookup.host_is_lan(best)) if lookup.host_allowed(best, inner_public) else None


def scan(url: str) -> dict | None:
    """{"codec", "bitrate", "sample_rate"} of a stream (those that could be
    told), or None. "partial": taken from headers only, not from the audio."""
    try:
        return _scan(url, False)
    except Exception:  # noqa: BLE001 - odd data from a server must not stop a pass
        return None


def scan_and_store(player, stream_ids: list[str]) -> None:
    """Scans these stations (one retry each) and saves the results in one write."""
    streams = [s for s in (player.get_stream(i) for i in stream_ids) if s]

    def one(s: dict) -> dict | None:
        info = scan(s["url"])
        if info is None:
            time.sleep(1.5)
            info = scan(s["url"])
        return info

    try:
        with ThreadPoolExecutor(max_workers=lookup.CONCURRENCY) as pool:
            infos = list(pool.map(one, streams))
        player.set_streams_info({s["id"]: (s["url"], info) for s, info in zip(streams, infos) if info})
    finally:
        lookup.release_memory()


def start_scan(player, stream_ids: list[str]) -> threading.Thread:
    t = threading.Thread(target=scan_and_store, args=(player, stream_ids), name="stream-info", daemon=True)
    t.start()
    return t
