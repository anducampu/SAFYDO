"""Core player — streams, USB files, mpv IPC."""

from __future__ import annotations

import hashlib
import json
import random
import re
import os
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from backend.services.audio_verify import (
    bt_connected,
    ensure_playback_ready,
    restart_mpv_service,
    verify_audio,
)
from backend.services import cover_art, dbus_bluez, main_volume, station_lookup, stream_info, wired
from backend.services.eq import EqService
from backend.services.links import IMPERSONATE, platform_of
from backend.services.mpv import MpvClient, MpvError
from backend.textsafe import LINK_DIR, display
from backend.services.spectrum import SpectrumTap
from backend.services.volume_hw import read_hw_volume, set_hw_volume, speaker_has_remote_volume, transport_path_for_mac

# Where the speaker starts when sync first takes over from software attenuation.
LOGO_SIDE = 512
SAFE_SPEAKER_LEVEL = 20
VOLUME_REPROBE_S = 600.0
# How long after a (re)connect the speaker's volume reports are its own start-up
# and not somebody at its buttons.
LINK_SETTLE_S = 8.0

# Rewind window on live streams = mpv's back buffer (demuxer-max-back-bytes,
# RAM). Sized from the stream's bitrate, capped so a long window on a
# high-bitrate stream cannot crowd a 512 MB board.
REWIND_DEFAULT_MIN = 10
# 96 MB holds 30 min up to ~430 kbps of measured cache cost (a 168 kbps MP3
# station costs ~320). Full, it takes a 472 MB 3 A+ to ~280 MB used.
REWIND_CAP_BYTES = 96 * 1024 * 1024
REWIND_FALLBACK_KBPS = 192
# Kept behind playback even with rewind off. mpv drops a song title together
# with the packets it came with, as soon as they are read, and that is a second
# or more before they are heard (output buffer, Bluetooth). With nothing kept,
# the old title is gone before its successor is due, mpv sees no change and
# shows the first title for hours (Riviera Radio, 2026-12-27).
TITLE_BACK_S = 30
TITLE_BACK_BYTES = 512 * 1024
# "Live" sits this far behind the newest cached byte: what mpv keeps ahead of
# playback anyway (measured ~13 s on a 160 kbps stream). Jumping to the very
# end would leave no buffer and the first network hiccup would be audible.
LIVE_LEAD_S = 10.0
QUEUE_LIST = Path("/run/audio-player/queue.m3u")
LOCAL_BACK_BYTES = 4 * 1024 * 1024
# Resumed at the file and second they were at (see PlayerService._spot).
LOCAL_QUEUE_SOURCES = ("usb", "usb_folder", "file_playlist")

AUDIO_EXTENSIONS = {".mp3", ".flac", ".ogg", ".wav", ".m4a", ".aac", ".opus", ".wma", ".aiff", ".aif"}

ADDED_AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")


def _normalize_genres(raw) -> str:
    """One or more genres, comma-separated: "ambient,chill ;Chill" -> "AMBIENT, CHILL".
    The UI splits on the comma, so a station sits under every genre it lists."""
    seen: list[str] = []
    for part in str(raw or "").replace(";", ",").split(","):
        g = part.strip().upper()
        if g and g not in seen:
            seen.append(g)
    return ", ".join(seen) or "VA"


class PlayerService:
    def __init__(
        self,
        install_dir: Path,
        state_dir: Path,
        mpv_socket: Path,
        cfg_get,
        cfg_set,
    ) -> None:
        self.install_dir = install_dir
        self.state_dir = state_dir
        self.mpv = MpvClient(mpv_socket)
        # The FM transmitter on: mpv stays at 100 % on every route, so the
        # transmitter's copy (taken after mpv) never follows the main volume;
        # outputs.apply_main() puts the main volume on each other output.
        self.mpv.volume_pinned = main_volume.split
        self.on_main_volume = None  # Outputs.apply_main, wired in by main.py
        self.streams_path = install_dir / "config" / "streams.json"
        self.usb_mount = Path(cfg_get("paths.usb_mount") or "/media/usb")
        self.state_file = state_dir / "player_state.json"
        self.stop_marker = state_dir / "stopped"
        self.usb_cache_file = state_dir / "usb_tracks.json"
        self.eq = EqService(
            install_dir / "config" / "eq_presets.json",
            cfg_get,
            cfg_set,
            self.mpv,
        )
        self.spectrum = SpectrumTap(self.mpv)
        self._viz_active = False
        self.radio = None  # RadioService, wired in backend.config
        self.links = None  # LinksService, wired in backend.config
        self.file_playlists = None
        self._streams_cache: tuple | None = None
        self._streams_rev: tuple | None = None
        # Every path that builds or edits mpv's queue holds this, so two plays
        # (or a play and a live edit, or a resume from the outputs thread)
        # cannot interleave their loadfile/playlist-move commands. A newer play
        # bumps _play_gen, and an older one still appending stops early.
        self._play_lock = threading.RLock()
        self._play_gen = 0
        self._asked = self._waiting = 0  # plays asked for and on their way, see _make_ready
        self._resuming: int | None = None  # the thread in resume_last()
        self.mpv.on_load = lambda: self.stop_marker.unlink(missing_ok=True)
        # Where local playback was (source, file, seconds), from the 1 Hz
        # status. RAM only: it lets a resume after a speaker drop or an output
        # change carry on in place, without writing the SD every second.
        self._spot: dict | None = None  # FilePlaylists, wired in backend.config
        self.recorder = None  # Recorder, wired in backend.config
        self.codec = None  # CodecZero, wired in backend.main
        self.cast = None  # Cast (AirPlay, Spotify), wired in backend.main
        self._volume_ignored_by: str | None = None
        self._volume_ignored_at = 0.0
        self._volume_lock = threading.Lock()
        # The speaker's link the volume was last read on, and until when it is
        # still settling (see _settling).
        self._volume_link: str | None = None
        self._link_settled_at = 0.0
        self._speaker_levels: dict[str, int] = {}
        self._link_wake = threading.Event()
        # streams.json is read-modify-written from request threads and the logo
        # batch; one lock keeps a logo write from racing an editor save.
        self._streams_lock = threading.RLock()
        self._cfg_get = cfg_get
        self._cfg_set = cfg_set
        # Rewind sizing per playing file: highest bytes/s seen, budget last set.
        self._rewind_path: str | None = None
        self._rewind_bps = 0.0
        self._rewind_source = "fallback"
        self._rewind_budget = 0
        # Set when mpv's property may no longer match _rewind_budget, so the
        # next apply_rewind() writes it. Not budget == 0: with rewind set to 0
        # minutes that is the real budget, and it was rewritten every second.
        self._rewind_stale = True

    @staticmethod
    def _is_disabled(s: dict) -> bool:
        return bool(s.get("disabled") or s.get("disable"))

    def list_streams(self, favorites_only: bool = False, include_disabled: bool = False) -> list[dict]:
        # Parsed once per version of the file (stat signature, as cfg_get does):
        # the list is read per request and per id lookup, often on the event
        # loop. Each caller gets its own dicts, so an edit cannot touch the cache.
        st = self.streams_path.stat()
        sig = (st.st_ino, st.st_mtime_ns, st.st_size)
        cached = self._streams_cache
        if cached is None or cached[0] != sig:
            data = json.loads(self.streams_path.read_text())
            cached = (sig, data.get("streams") or [])
            self._streams_cache = cached
        streams = [dict(s) for s in cached[1]]
        if not include_disabled:
            streams = [s for s in streams if not self._is_disabled(s)]
        if favorites_only:
            streams = [s for s in streams if s.get("favorite")]
        return streams

    def get_stream(self, stream_id: str) -> dict | None:
        # Resolve any station by id (even disabled) so resume/id-play still work.
        for stream in self.list_streams(include_disabled=True):
            if stream.get("id") == stream_id:
                return stream
        return None

    def _write_streams(self, streams: list[dict]) -> None:
        with self._streams_lock:
            tmp = self.streams_path.with_suffix(".json.part")
            tmp.write_text(json.dumps({"streams": streams}, indent=2, ensure_ascii=False) + "\n")
            # Written atomically (power loss mid-write must not empty the list),
            # keeping the original owner/mode so it stays editable over SSH.
            try:
                st = self.streams_path.stat()
                os.chmod(tmp, st.st_mode & 0o7777)
                os.chown(tmp, st.st_uid, st.st_gid)
            except OSError:
                pass
            tmp.replace(self.streams_path)
            station_lookup.prune_logos({str(s[k]) for s in streams for k in ("logo", "eink_logo") if s.get(k)})

    def streams_snapshot(self) -> tuple[str, list[dict]]:
        """(revision, every station): the revision is the content's hash, so it
        changes with any edit, and only then. Hashed once per file version."""
        with self._streams_lock:
            streams = self.list_streams(include_disabled=True)
            sig = self._streams_cache[0]
            if self._streams_rev is None or self._streams_rev[0] != sig:
                blob = json.dumps(streams, sort_keys=True, ensure_ascii=False).encode("utf-8", "replace")
                self._streams_rev = (sig, hashlib.sha256(blob).hexdigest()[:20])
            return self._streams_rev[1], streams

    def sync_streams(self, streams: list[dict], rev: str) -> bool:
        """Stores a list merged by station_sync, already cleaned. False when the
        list changed since revision [rev]: the merge didn't know that edit."""
        with self._streams_lock:
            current, before = self.streams_snapshot()
            if current != rev:
                return False
            if streams != before:
                self._write_streams(streams)
            return True

    @staticmethod
    def _slug(text: str) -> str:
        s = re.sub(r"[^a-z0-9]+", "-", text.strip().lower()).strip("-")
        return s or "stream"

    def clean_stream(self, data: dict) -> dict:
        return self._clean_stream(data)

    def _clean_stream(self, data: dict) -> dict:
        name = str(data.get("name", "")).strip()
        url = str(data.get("url", "")).strip()
        if not name:
            raise ValueError("name is required")
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError(f"url must be http(s): {url or '(empty)'}")
        out = {
            "name": name,
            "url": url,
            "genre": _normalize_genres(data.get("genre")),
            "category": (str(data.get("category", "") or "").strip() or "Radio"),
            "favorite": bool(data.get("favorite", False)),
        }
        # Optional fields, carried only when set so the JSON stays tidy.
        homepage = str(data.get("homepage") or "").strip()
        if homepage and urlparse(homepage).scheme in ("http", "https"):
            out["homepage"] = homepage
        color = str(data.get("color") or "").strip().lower()
        if re.fullmatch(r"#[0-9a-f]{6}", color):
            out["color"] = color
        logo = str(data.get("logo") or "").strip()
        if station_lookup.LOGO_NAME_RE.match(logo):
            out["logo"] = logo
        # The e-paper: which version of the logo, and a picture of its own.
        if data.get("eink") in ("flat", "photo", "mono", "invert"):  # auto isn't stored
            out["eink"] = data["eink"]
        eink_logo = str(data.get("eink_logo") or "").strip()
        if station_lookup.LOGO_NAME_RE.match(eink_logo) and not eink_logo.endswith(".svg"):
            out["eink_logo"] = eink_logo
        out.update(stream_info.clean(data))
        added = str(data.get("added_at") or "").strip()
        if ADDED_AT_RE.fullmatch(added):
            out["added_at"] = added
        if self._is_disabled(data):
            out["disabled"] = True
        return out

    @staticmethod
    def _now() -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")

    @staticmethod
    def _without_audio_info(s: dict) -> dict:
        return {k: v for k, v in s.items() if k not in stream_info.FIELDS}

    def set_streams_info(self, found: dict[str, tuple[str, dict]]) -> int:
        """Stores scanned codec/bitrate/sample rate: {id: (url scanned, info)}.
        A station whose address changed since the scan is left alone. One write
        for the whole pass, and none when nothing changed (SD card)."""
        with self._streams_lock:
            streams = self.list_streams(include_disabled=True)
            stored, changed = 0, False
            for i, s in enumerate(streams):
                url, info = found.get(s.get("id"), (None, None))
                if not info or s.get("url") != url:
                    continue
                new = stream_info.clean(info)
                # Header-only answers fill gaps; they don't replace a real reading.
                merged = {**new, **s} if info.get("partial") else {**self._without_audio_info(s), **new}
                stored += 1
                if merged != s:
                    streams[i] = merged
                    changed = True
            if changed:
                self._write_streams(streams)
            return stored

    def update_stream(self, stream_id: str, fields: dict) -> dict | None:
        """Merges [fields] into one station (validated like any edit); None if unknown."""
        with self._streams_lock:
            streams = self.list_streams(include_disabled=True)
            for i, s in enumerate(streams):
                if s.get("id") == stream_id:
                    if fields.get("url") and fields["url"].strip() != s.get("url"):
                        s = self._without_audio_info(s)  # described the old address
                    merged = {k: v for k, v in {**s, **fields}.items() if v is not None}
                    streams[i] = {"id": stream_id, **self._clean_stream(merged)}
                    self._write_streams(streams)
                    return streams[i]
        return None

    def set_stream_logo(self, stream_id: str, found: dict | None, field: str = "logo") -> dict | None:
        """Stores a logo found by station_lookup.find_logo (None clears it).
        File write and reference happen under one lock, so a concurrent save
        can't prune the file between the two."""
        if found and found["ext"] in ("png", "jpg", "webp") and found.get("side", 0) > LOGO_SIDE * 1.5:
            # Sites offer 2000 px squares: 16 MB each once a phone unpacks them.
            small = cover_art.smaller(found["data"], LOGO_SIDE)
            if small:
                found = {**found, "data": small, "ext": "png", "side": LOGO_SIDE}
        with self._streams_lock:
            if self.get_stream(stream_id) is None:
                return None
            name = station_lookup.store_logo(found) if found else ""
            return self.update_stream(stream_id, {field: name})

    def add_stream(self, data: dict) -> dict:
        with self._streams_lock:
            return self._add_stream(data)

    def _add_stream(self, data: dict) -> dict:
        streams = self.list_streams(include_disabled=True)
        clean = self._clean_stream(data)
        for n, s in enumerate(streams, 1):
            if s.get("url") == clean["url"]:
                hidden = ", hidden" if self._is_disabled(s) else ""
                raise ValueError(f"Already in the list: {s.get('name')} (number {n}{hidden})")
        ids = {s.get("id") for s in streams}
        base = self._slug(clean["name"])
        sid, n = base, 2
        while sid in ids:
            sid, n = f"{base}-{n}", n + 1
        stream = {"id": sid, **clean, "added_at": self._now()}
        streams.append(stream)
        self._write_streams(streams)
        return stream

    def replace_streams(self, streams_in: list, known: list[str] | None = None) -> list[dict]:
        with self._streams_lock:
            return self._replace_streams(streams_in, known)

    def _replace_streams(self, streams_in: list, known: list[str] | None = None) -> list[dict]:
        if not isinstance(streams_in, list):
            raise ValueError("streams must be a list")
        if known is not None:
            # An editor that was open while the list changed (a sync, another
            # page): what it never saw stays, what is gone meanwhile stays gone.
            current = self.list_streams(include_disabled=True)
            ids_now, seen = {s.get("id") for s in current}, set(known)
            streams_in = [
                s for s in streams_in
                if not (isinstance(s, dict) and s.get("id") in seen and s.get("id") not in ids_now)
            ] + [s for s in current if s.get("id") not in seen]
        out: list[dict] = []
        ids: set[str] = set()
        before = {s.get("id"): s for s in self.list_streams(include_disabled=True)}
        now = self._now()
        for item in streams_in:
            if not isinstance(item, dict):
                raise ValueError("each stream must be an object")
            clean = self._clean_stream(item)
            clean = self._keep_scanned(clean, before.get(str(item.get("id") or "").strip()), now)
            sid = str(item.get("id") or "").strip() or self._slug(clean["name"])
            base, n = sid, 2
            while sid in ids:
                sid, n = f"{base}-{n}", n + 1
            ids.add(sid)
            out.append({"id": sid, **clean})
        self._write_streams(out)
        return out

    def _keep_scanned(self, new: dict, old: dict | None, now: str) -> dict:
        """The scanned fields of one saved row. The editor sends back what it
        loaded, so after a new address they still describe the old one; a page
        or file that doesn't know these fields must not erase them either."""
        if old is None:
            return {**new, "added_at": new.get("added_at") or now}
        info, old_info = stream_info.clean(new), stream_info.clean(old)
        if new["url"] != old.get("url"):
            if info == old_info:
                new = self._without_audio_info(new)
        else:
            new = {**new, **old_info, **info}
        if not new.get("added_at") and old.get("added_at"):
            new["added_at"] = old["added_at"]
        return new

    def delete_stream(self, stream_id: str) -> bool:
        with self._streams_lock:
            return self._delete_stream(stream_id)

    def _delete_stream(self, stream_id: str) -> bool:
        streams = self.list_streams(include_disabled=True)
        kept = [s for s in streams if s.get("id") != stream_id]
        if len(kept) == len(streams):
            return False
        self._write_streams(kept)
        return True

    def play_stream(self, stream_id: str) -> dict:
        stream = self.get_stream(stream_id)
        if not stream:
            raise ValueError(f"unknown stream: {stream_id}")
        return self.play_url(stream["url"], meta=stream)

    def play_url(self, url: str, meta: dict | None = None) -> dict:
        parsed = urlparse(url.strip())
        if parsed.scheme in ("", "file"):
            local = Path(parsed.path if parsed.scheme == "file" else url)
            return self.play_file(str(local), meta=meta)
        if parsed.scheme not in ("http", "https"):
            raise ValueError(f"unsupported URL scheme: {parsed.scheme or '(none)'}")
        # No _ensure_mpv() here on purpose: ensure_playback_ready() is strictly
        # more capable — it connects Bluetooth first and only then restarts mpv.
        # Guarding ahead of it meant a missing socket raised before the routine
        # that knows how to repair it ever ran.
        # Streams over congested 2.4 GHz (BT coexistence) can take >5 s to
        # open — give them longer before declaring failure.
        return self._play_remote(url, url, "stream", meta, playback_timeout=12.0)

    def play_link(self, url: str, meta: dict | None = None) -> dict:
        """A YouTube/SoundCloud/... page, played through mpv's ytdl_hook.

        The ytdl:// prefix sends it to yt-dlp straight away. Without it mpv
        first tries the page as a media file, fails, and only then falls back —
        one wasted HTTP fetch plus a demuxer probe on every play.
        """
        if urlparse(url).scheme not in ("http", "https"):
            raise ValueError("link must be an http(s) URL")
        # yt-dlp has to resolve the page (and, on YouTube, solve a JS challenge)
        # before mpv can even open the audio: measured in seconds on a Pi.
        return self._play_remote(
            f"ytdl://{url}", url, "link", meta, playback_timeout=30.0, options=self._link_options(url)
        )

    def _link_options(self, url: str) -> str | None:
        """Per-file mpv options for one web link. Account cookies (Vimeo) and
        browser impersonation (Rumble) apply to that entry only and reset when
        the next one loads — also inside a playlist mixing platforms."""
        cookies = self.links.cookies_for(url) if self.links else None
        raw = []
        if cookies:
            raw.append(f"cookies={cookies}")
        impersonate = IMPERSONATE.get(platform_of(url) or "")
        if impersonate:
            raw.append(f"impersonate={impersonate}")
        # mpv key/value list: entries joined by ",".
        return f"ytdl-raw-options={','.join(raw)}" if raw else None

    def play_link_playlist(
        self, links: list[dict], meta: dict, *, start: int | None = None, shuffle: bool = False, loop: bool = False
    ) -> dict:
        """Load a saved playlist into mpv's own playlist. mpv resolves each
        entry through ytdl_hook only when it becomes current, so a long list
        costs nothing up front. The chosen entry loads first (it starts while
        the rest are queued around it, in order)."""
        if not links:
            raise ValueError("this playlist is empty")
        targets = [f"ytdl://{l['url']}" for l in links]
        options = [self._link_options(l["url"]) for l in links]
        return self._play_queue(
            targets, options, meta, source="link_playlist", start=start, shuffle=shuffle, loop=loop,
            playback_timeout=30.0,
        )

    def play_file_queue(
        self,
        paths: list[str],
        meta: dict,
        *,
        source: str,
        start: int | None = None,
        shuffle: bool = False,
        loop: bool = False,
        listed: bool = False,
    ) -> dict:
        """A folder or a saved file playlist, as one mpv queue. Every path is
        checked against the media mounts; files that went missing (a stick
        swapped since the list was made) are left out. listed: the paths come
        straight from folder_files (inside a source root, just seen), so the
        per-file resolve + stat is skipped."""
        if listed:
            return self._play_queue(
                list(paths), [None] * len(paths), meta, source=source, start=start, shuffle=shuffle,
                loop=loop, playback_timeout=6.0,
            )
        resolved = []
        for path in paths:
            try:
                resolved.append(str(self._resolve_usb_path(path)))
            except ValueError:
                continue
        if not resolved:
            raise ValueError("none of these files are available — is the drive plugged in?")
        if start is not None and 0 <= start < len(paths):
            # Start on the chosen file even when earlier ones were skipped.
            try:
                start = resolved.index(str(self._resolve_usb_path(paths[start])))
            except ValueError:
                start = 0
        return self._play_queue(
            resolved, [None] * len(resolved), meta, source=source, start=start, shuffle=shuffle, loop=loop,
            playback_timeout=6.0,
        )

    def play_folder(
        self,
        source_id: str,
        subpath: str,
        *,
        recursive: bool = False,
        shuffle: bool = False,
        loop: bool = False,
        start_path: str | None = None,
    ) -> dict:
        """Every audio file in a folder (and its subfolders if asked), in
        browse order, as one queue."""
        from backend.services import files as files_svc

        folder, paths = files_svc.folder_files(source_id, subpath, recursive)
        if not paths:
            raise ValueError("no audio files in this folder" + ("" if recursive else " (try with subfolders)"))
        start = paths.index(start_path) if start_path in paths else None
        meta = {
            "name": display(folder.name) or "Folder",
            "genre": "Folder",
            "folder_source": source_id,
            "folder_path": (subpath or "").strip("/"),
            "recursive": recursive,
            "shuffle": shuffle,
            "loop": loop,
            "count": len(paths),
        }
        return self.play_file_queue(
            paths, meta, source="usb_folder", start=start, shuffle=shuffle, loop=loop, listed=True
        )

    def queue_playing(self, source: str) -> str | None:
        """The saved playlist id when that kind of queue is what mpv is playing.
        The saved state alone outlives a Stop or an ended queue: editing a
        stopped playlist must not fill an idle mpv with its entries."""
        saved = self.saved_state()
        if saved.get("source") != source or self._mpv_idle():
            return None
        return (saved.get("meta") or {}).get("playlist_id")

    def _mpv_idle(self) -> bool:
        if not self.mpv.available():
            return True
        return bool(self.mpv.get_property_safe("idle-active", True))

    def folder_paths_playing(self) -> list[str] | None:
        """The saved order of the folder that is playing, for un-shuffling."""
        from backend.services import files as files_svc

        saved = self.saved_state()
        if saved.get("source") != "usb_folder" or self._mpv_idle():
            return None
        meta = saved.get("meta") or {}
        try:
            _, paths = files_svc.folder_files(
                meta.get("folder_source", "usb"), meta.get("folder_path", ""), bool(meta.get("recursive"))
            )
        except ValueError:
            return None
        return paths

    def update_saved_meta(self, **changes) -> None:
        """Keep the saved state's modes in step with a live change (resume)."""
        saved = self.saved_state()
        if not saved:
            return
        fields = {k: v for k, v in saved.items() if k not in ("updated_at", "audio_check")}
        fields["meta"] = {**(saved.get("meta") or {}), **changes}
        self._write_state(**fields)

    def _play_queue(
        self,
        targets: list[str],
        options: list[str | None],
        meta: dict,
        *,
        source: str,
        start: int | None,
        shuffle: bool,
        loop: bool,
        playback_timeout: float,
    ) -> dict:
        with self._play_lock:
            self._play_gen += 1
            gen = self._play_gen
            # No entry chosen: shuffled starts anywhere.
            if start is None:
                start = random.randrange(len(targets)) if shuffle else 0
            start = max(0, min(start, len(targets) - 1))
            self._make_ready()
            self._leave_radio()
            self.mpv.set_property("loop-playlist", "inf" if loop else "no")
            if not any(options) and len(targets) > 1 and self._write_queue_list(targets):
                # Local files: the whole queue in one command, starting on the
                # chosen entry (playlist-start), instead of one IPC per file.
                self.mpv.set_property("playlist-start", start)
                try:
                    self.mpv.loadlist(str(QUEUE_LIST), "replace")
                finally:
                    self.mpv.set_property("playlist-start", "auto")
            else:
                self.mpv.load(targets[start], "replace", options[start])
                for i in range(start):
                    # insert-at keeps the list in playlist order around the started entry
                    self.mpv.loadfile(targets[i], "insert-at", options[i], index=i)
                for i in range(start + 1, len(targets)):
                    self.mpv.loadfile(targets[i], "append", options[i])
            if shuffle:
                self._shuffle_keeping_all()
            self.mpv.pause(False)
            state = self._write_state(source=source, url=None, meta=meta)
        self._verify_playback(state, playback_timeout=playback_timeout)
        if gen == self._play_gen:
            self.refresh_audio_filters()
            self.apply_rewind()
        return state

    @staticmethod
    def _write_queue_list(targets: list[str]) -> bool:
        """The queue as an m3u in tmpfs. False if a name cannot go in one."""
        if any("\n" in t or "\r" in t for t in targets):
            return False
        try:
            QUEUE_LIST.parent.mkdir(parents=True, exist_ok=True)
            tmp = QUEUE_LIST.with_suffix(".tmp")
            tmp.write_bytes(b"#EXTM3U\n" + b"".join(os.fsencode(t) + b"\n" for t in targets))
            os.replace(tmp, QUEUE_LIST)
            return True
        except OSError:
            return False

    def _shuffle_keeping_all(self) -> None:
        """playlist-shuffle leaves the playing entry at a random index; without
        loop mpv then plays only what follows it, skipping on average half the
        queue. Moving the playing entry to the front keeps every entry ahead."""
        self.mpv.command("playlist-shuffle")
        pos = self.mpv.get_property_safe("playlist-pos")
        if isinstance(pos, int) and pos > 0:
            self.mpv.command("playlist-move", pos, 0)

    def set_playlist_modes(
        self, links: list[dict], *, shuffle: bool | None = None, loop: bool | None = None
    ) -> None:
        """Apply a link playlist's shuffle/loop change to what is playing now."""
        self._set_queue_modes(lambda: self.sync_playlist(links, reorder=True), shuffle=shuffle, loop=loop)

    def set_file_queue_modes(
        self, paths: list[str], *, shuffle: bool | None = None, loop: bool | None = None
    ) -> None:
        """The same for a folder or a file playlist that is playing."""
        self._set_queue_modes(lambda: self.sync_file_queue(paths, reorder=True), shuffle=shuffle, loop=loop)

    def _set_queue_modes(self, resync, *, shuffle: bool | None, loop: bool | None) -> None:
        with self._play_lock:
            if loop is not None:
                self.mpv.set_property("loop-playlist", "inf" if loop else "no")
            if shuffle:
                self._shuffle_keeping_all()
            elif shuffle is False:
                # Not playlist-unshuffle: that restores mpv's order from before the
                # shuffle, which misses any edit made since. The saved order is truth.
                resync()

    def sync_playlist(self, links: list[dict], *, reorder: bool) -> None:
        """Make mpv's queue match a saved link playlist (see _sync_queue)."""
        wanted = [f"ytdl://{l['url']}" for l in links]
        options = {f"ytdl://{l['url']}": self._link_options(l["url"]) for l in links}
        self._sync_queue(wanted, options, reorder=reorder)

    def sync_file_queue(self, paths: list[str], *, reorder: bool) -> None:
        """Make mpv's queue match a file playlist after an edit."""
        wanted = []
        for path in paths:
            try:
                wanted.append(str(self._resolve_usb_path(path)))
            except ValueError:
                continue
        self._sync_queue(list(dict.fromkeys(wanted)), {}, reorder=reorder)

    def _sync_queue(self, wanted: list[str], options: dict[str, str | None], *, reorder: bool) -> None:
        """Make mpv's queue match a saved list without interrupting the entry
        that is playing: drop removed entries, append new ones, and (unless
        shuffled) move everything into the saved order.

        An entry removed while it plays keeps playing (removing it would cut
        it off); it is moved past the end so the queue stops — or loops —
        after it, as if it had been the last one.

        The queue is read once and mirrored locally while editing (reading it
        back per entry was O(n²) in IPC: minutes for a 5000-file folder).
        """
        with self._play_lock:
            wanted_set = set(wanted)
            queue = self._queue()
            keys = [self._queue_key(e, wanted_set) for e in queue]
            current = next((i for i, e in enumerate(queue) if e.get("current")), None)
            current_key = keys[current] if current is not None else None

            # Remove from the end so earlier indices stay valid.
            for i in range(len(keys) - 1, -1, -1):
                if keys[i] not in wanted_set and keys[i] != current_key:
                    self.mpv.command("playlist-remove", i)
                    del keys[i]
            present = set(keys)
            for name in wanted:
                if name not in present:
                    self.mpv.loadfile(name, "append", options.get(name))
                    keys.append(name)
                    present.add(name)
            if not reorder:
                return
            for target_index, name in enumerate(wanted):
                try:
                    j = keys.index(name, target_index)
                except ValueError:
                    continue
                if j != target_index:
                    # j > target_index here (0..target_index-1 are settled), so
                    # the entry lands exactly at target_index.
                    self.mpv.command("playlist-move", j, target_index)
                    keys.insert(target_index, keys.pop(j))

    @staticmethod
    def _queue_key(entry: dict, wanted_set: set[str]) -> str:
        """The saved-list name an mpv queue entry stands for.

        A non-UTF-8 file goes to mpv as a symlink in LINK_DIR (textsafe), and a
        web playlist link is expanded by ytdl_hook into children that keep the
        link only in playlist-path; both must still count as that entry."""
        name = entry["filename"]
        if name in wanted_set:
            return name
        if name.startswith(str(LINK_DIR) + "/"):
            try:
                target = os.readlink(name)
                if target in wanted_set:
                    return target
            except OSError:
                pass
        origin = entry.get("playlist-path")
        if isinstance(origin, str) and origin in wanted_set:
            return origin
        return name

    def _queue(self) -> list[dict]:
        queue = self.mpv.get_property_safe("playlist") or []
        return [e for e in queue if isinstance(e, dict) and "filename" in e]

    def playlist_step(self, forward: bool) -> dict:
        self._refuse_pause_on_radio()
        try:
            self.mpv.command("playlist-next" if forward else "playlist-prev", "weak")
        except MpvError as exc:
            raise ValueError("no further entry in the playlist") from exc
        return self.status()

    def _play_remote(
        self,
        target: str,
        url: str,
        source: str,
        meta: dict | None,
        *,
        playback_timeout: float,
        options: str | None = None,
    ) -> dict:
        # No _ensure_mpv() here on purpose: ensure_playback_ready() is strictly
        # more capable — it connects Bluetooth first and only then restarts mpv.
        self._make_ready()
        self._leave_radio()
        self._load_single(target, options)
        self.mpv.pause(False)
        # default False: a momentarily busy IPC read must not trigger a
        # spurious stop+reload (double teardown audible as a long gap)
        if bool(self.mpv.get_property_safe("pause", False)):
            self.mpv.stop()
            self._load_single(target, options)
            self.mpv.pause(False)
        state = self._write_state(source=source, url=url, meta=meta or {})
        self._verify_playback(state, playback_timeout=playback_timeout)
        self.refresh_audio_filters()
        self.apply_rewind()
        return state

    def _make_ready(self) -> None:
        """Output there, mpv on it. That can take over a minute (a speaker that
        has to be connected), so a Stop or a newer choice meanwhile wins."""
        asked = time.monotonic()
        # Connecting the speaker for a play also sets off the resume that comes
        # with every reconnect: that one never wins over a choice.
        resume = self._resuming == threading.get_ident()
        if resume and self._waiting:
            raise MpvError("something else was chosen")
        self._asked += not resume
        turn = self._asked
        self._waiting += not resume
        try:
            ensure_playback_ready(self.mpv, self._cfg_get, self.install_dir)
        finally:
            self._waiting -= not resume
        if self.stopped_at > asked:
            raise MpvError("stopped before it began")
        if self._asked != turn:
            raise MpvError("something else was chosen")
        try:
            self.enforce_mute()  # a restarted mpv: not one loud second first
        except (MpvError, OSError):
            pass

    def _load_single(self, target: str, options: str | None = None) -> None:
        """Replace whatever plays with one source. loop-playlist is global in
        mpv: left at a looped link playlist's "inf", a single file played next
        would repeat forever."""
        with self._play_lock:
            self._play_gen += 1
            self.mpv.set_property("loop-playlist", "no")
            self.mpv.load(target, "replace", options)

    def apply_stream_settings(self, settings: dict) -> dict:
        """Push Settings -> Streams into the running mpv (mpv_daemon.sh passes
        the same values as flags when mpv starts)."""
        from backend.services import stream_settings

        if self.mpv.available():
            for prop, value in stream_settings.mpv_properties(settings):
                try:
                    self.mpv.set_property(prop, value)
                except MpvError:
                    pass  # one stubborn property must not block the rest
        return settings

    def _cfg_number(self, key: str, default: int) -> int:
        """A saved 0 is a choice (rewind off, volume 0): only a missing or
        unreadable value gives the default, so never `cfg_get(key) or default`."""
        try:
            return int(float(self._cfg_get(key)))
        except (TypeError, ValueError, OverflowError):
            return default

    def rewind_minutes(self) -> int:
        return max(0, self._cfg_number("audio.rewind_minutes", REWIND_DEFAULT_MIN))

    def apply_rewind(self, mpv_status: dict | None = None) -> int:
        """Size mpv's back buffer (RAM) to hold the configured rewind window.

        The rate is what the cache really costs: bytes held / seconds held,
        read from demuxer-cache-state once 20 s are in, so container overhead
        and VBR are already counted. Before that, the stream's declared
        bitrate +10 %; without one, 192 kbps. The highest rate seen for the
        file wins (VBR dips must not shrink the window under the user), and
        it starts over when the file changes (a playlist advancing). Called
        on every play, on a settings change, and from status() at 1 Hz;
        mpv is only touched when the budget moves by more than 5 %.
        """
        if mpv_status is None:
            mpv_status = self.mpv.status() if self.mpv.available() else {}
        if self._on_radio_fifo(mpv_status):
            return self._rewind_budget
        path = mpv_status.get("path")
        if path != self._rewind_path:
            self._rewind_path, self._rewind_bps, self._rewind_source = path, 0.0, "fallback"
            # Force a write: something else (radio.py leaving FM) may have
            # changed the property behind our cached budget.
            self._rewind_stale = True
        if isinstance(path, str) and path.startswith("/"):
            # A local file (USB, NAS, recording): seeking back reads the disk
            # again, so a back buffer only costs RAM — a FLAC album sized to the
            # rewind window took the full 96 MB cap.
            if self._rewind_stale or self._rewind_budget != LOCAL_BACK_BYTES:
                try:
                    self.mpv.set_property("demuxer-max-back-bytes", LOCAL_BACK_BYTES)
                    self._rewind_budget = LOCAL_BACK_BYTES
                    self._rewind_stale = False
                except MpvError:
                    pass
            return self._rewind_budget
        bps, source = self._measured_bps(mpv_status)
        rank = {"fallback": 0, "declared": 1, "measured": 2}
        if bps:
            better_source = rank[source] > rank[self._rewind_source]
            same_source_higher = source == self._rewind_source and bps > self._rewind_bps
            # A measurement replaces an estimate outright (even if lower);
            # within one kind, only a higher rate counts.
            if better_source or same_source_higher:
                self._rewind_bps, self._rewind_source = bps, source
        rate = self._rewind_bps or REWIND_FALLBACK_KBPS * 1000 / 8 * 1.1
        window = max(TITLE_BACK_S, self.rewind_minutes() * 60)
        budget = int(min(REWIND_CAP_BYTES, max(TITLE_BACK_BYTES, window * rate)))
        if self._rewind_stale or abs(budget - self._rewind_budget) > 0.05 * self._rewind_budget:
            try:
                self.mpv.set_property("demuxer-max-back-bytes", budget)
                self._rewind_budget = budget
                self._rewind_stale = False
            except MpvError:
                pass
        return self._rewind_budget

    @staticmethod
    def _on_radio_fifo(mpv_status: dict) -> bool:
        """Live raw PCM from a FIFO: the FM tuner, a Codec Zero input or a phone."""
        from backend.services.cast import is_cast
        from backend.services.codec_zero import FIFO as CODEC_FIFO
        from backend.services.radio import FIFO

        path = str(mpv_status.get("path") or "")
        return path in (str(FIFO), CODEC_FIFO) or is_cast(path)

    @staticmethod
    def _measured_bps(mpv_status: dict) -> tuple[float, str]:
        ranges = mpv_status.get("cache_ranges") or []
        held = sum(end - start for start, end in ranges)
        cached = mpv_status.get("cache_bytes") or 0
        if held >= 20 and cached > 0:
            return cached / held, "measured"
        kbps = (mpv_status.get("track_info") or {}).get("bitrate_kbps")
        if kbps:
            return kbps * 1000 / 8 * 1.1, "declared"
        return 0.0, "fallback"

    def rewind_info(self) -> dict:
        return {
            "rewind_bytes": self._rewind_budget,
            "rewind_kbps": round(self._rewind_bps * 8 / 1000) if self._rewind_bps else None,
            "rewind_rate_source": self._rewind_source,
            # What the budget really buys at this rate — less than asked when
            # the cap bites.
            "rewind_effective_minutes": (
                round(self._rewind_budget / self._rewind_bps / 60, 1)
                if self._rewind_bps and self._rewind_budget
                else None
            ),
        }

    def seek(self, position: float) -> dict:
        """Jump to an absolute position (s). With a length (link, local file)
        anywhere in it; on a live stream only inside the cached rewind window,
        where mpv can serve the seek from RAM."""
        self._refuse_pause_on_radio()
        duration = self.mpv.get_property_safe("duration")
        ranges = self.mpv._cache_ranges()
        if duration and not self._is_live():
            target = max(0.0, min(float(position), float(duration) - 1))
        elif ranges:
            start, end = ranges[0][0], ranges[-1][1]
            target = max(start, min(float(position), end - 1.0))
        else:
            raise ValueError("nothing seekable is playing")
        self.mpv.command("seek", target, "absolute")
        return self.status()

    def go_live(self) -> dict:
        """Back to the live edge: the end of the cached data."""
        self._refuse_pause_on_radio()
        ranges = self.mpv._cache_ranges()
        if not ranges:
            raise ValueError("no live buffer to jump in")
        self.mpv.command("seek", max(ranges[-1][0], ranges[-1][1] - LIVE_LEAD_S), "absolute")
        self.mpv.pause(False)
        return self.status()

    def _is_live(self, saved: dict | None = None) -> bool:
        # Not from mpv's duration: on a live HTTP stream it reports the length
        # of the cache (it grows), so it cannot tell live from finite.
        saved = self.saved_state() if saved is None else saved
        meta = saved.get("meta") or {}
        # Said explicitly by whoever started it (a directory knows a Jamendo
        # track is a file); otherwise a "stream" is radio — the station list,
        # a pasted URL — and anything else is finite.
        if isinstance(meta.get("is_live"), bool):
            return meta["is_live"]
        return saved.get("source") == "stream"

    def play_file(self, path: str, meta: dict | None = None) -> dict:
        file_path = self._resolve_usb_path(path)
        # No _ensure_mpv() here on purpose: ensure_playback_ready() is strictly
        # more capable — it connects Bluetooth first and only then restarts mpv.
        # Guarding ahead of it meant a missing socket raised before the routine
        # that knows how to repair it ever ran.
        self._make_ready()
        self._leave_radio()
        self._load_single(str(file_path))
        self.mpv.pause(False)
        file_meta = {"filename": display(file_path.name), **(meta or {})}
        state = self._write_state(source="usb", path=str(file_path), meta=file_meta)
        self._verify_playback(state, playback_timeout=6.0)
        self.refresh_audio_filters()
        return state

    def play_recording(self, path: Path, meta: dict | None = None) -> dict:
        """A file from the Recordings browser (the caller resolved the id, so
        the path is inside a recordings folder)."""
        self._make_ready()
        self._leave_radio()
        self._load_single(str(path))
        self.mpv.pause(False)
        state = self._write_state(source="recording", path=str(path), meta={"genre": "Recording", **(meta or {})})
        self._verify_playback(state, playback_timeout=6.0)
        self.refresh_audio_filters()
        return state

    def _verify_playback(self, state: dict, *, playback_timeout: float) -> None:
        """Raise only on real failures. "Not playing yet but mpv is still
        opening the source" (idle=False) is returned as a warning instead of
        a 503 — the stream usually starts a moment later and the old hard
        failure showed a UI error over working audio."""
        check = verify_audio(
            self.mpv,
            self._cfg_get,
            self.install_dir,
            require_playback=True,
            playback_timeout=playback_timeout,
        )
        state["audio_check"] = check
        if check["ok"]:
            return
        still_opening = set(check["failures"]) == {"playback_not_active"} and not check[
            "mpv"
        ]["idle"]
        if still_opening:
            check["warnings"].append("playback_still_buffering")
            return
        raise MpvError(f"playback verify failed: {', '.join(check['failures'])}")

    def _viz_filters_present(self) -> bool:
        if not self.mpv.available():
            return False
        af = self.mpv.get_property_safe("af") or []
        if not isinstance(af, list):
            return False
        for entry in af:
            if not isinstance(entry, dict) or entry.get("name") != "lavfi":
                continue
            graph = str((entry.get("params") or {}).get("graph", ""))
            # "viztap" identifies the current multi-band graph; a bare
            # "astats" match would also accept the legacy single-RMS chain
            # and skip upgrading it.
            if "viztap" in graph:
                # The 5-band branch is only there while it is wanted: a graph
                # with the wrong one is rebuilt.
                return ("vizbands" in graph) == self.spectrum.bands_wanted
        return False

    def set_viz_active(self, active: bool) -> None:
        self._viz_active = active
        if active:
            self.ensure_viz_filters()
        else:
            self.spectrum.set_attached(False)
            self.refresh_audio_filters()

    def ensure_viz_filters(self) -> None:
        if not self._viz_active:
            return
        if not self._viz_filters_present():
            self.refresh_audio_filters()
            self.spectrum.set_attached(True)

    def refresh_audio_filters(self) -> None:
        self.eq.apply(viz_active=self._viz_active, viz=self.spectrum)

    def verify(self, test_tone: bool = False, require_playback: bool = False) -> dict:
        self._ensure_mpv()
        return verify_audio(
            self.mpv,
            self._cfg_get,
            self.install_dir,
            test_tone=test_tone,
            require_playback=require_playback,
        )

    def _leave_radio(self) -> None:
        # The Codec Zero inputs are live captures too: any other source ends them.
        if getattr(self, "codec", None) is not None:
            self.codec.release()
        if getattr(self, "cast", None) is not None and self.cast.active:
            self.cast.release()
            self._rewind_stale = True
        if self.radio is not None:
            self.radio.release()
            # release() puts demuxer-max-back-bytes back to 50 MiB behind the
            # cached budget, and apply_rewind() skips FM, so its path check
            # misses that when the next stream is the one played before FM.
            # Stale makes the next apply_rewind() write the budget again.
            self._rewind_stale = True

    def _refuse_pause_on_radio(self) -> None:
        # The capture keeps running, so unpausing would play stale audio.
        if self.radio is not None and self.radio.listening:
            raise ValueError("Live radio cannot be paused; use Stop")
        if getattr(self, "codec", None) is not None and self.codec.listening:
            raise ValueError("A live input cannot be paused; use Stop")
        if getattr(self, "cast", None) is not None and self.cast.active:
            raise ValueError("Pause it on the phone, or use Stop")

    def pause(self, paused: bool = True) -> dict:
        self._refuse_pause_on_radio()
        self._ensure_mpv()
        if not paused and bool(self.mpv.get_property_safe("eof-reached", False)):
            self.mpv.command("seek", 0, "absolute")
        self.mpv.pause(paused)
        return self.status()

    def toggle_pause(self) -> dict:
        self._refuse_pause_on_radio()
        self._ensure_mpv()
        current = bool(self.mpv.get_property_safe("pause", True))
        return self.pause(not current)  # a finished file starts over

    # When the user last pressed Stop (time.monotonic()). The output watcher
    # resumes a source that stopped under a dying output, never one stopped on purpose.
    stopped_at = 0.0

    def stop(self) -> dict:
        self.note_stop()
        # A resume may hold the lock while it waits for a speaker. It sees
        # stopped_at when it is done; Stop doesn't wait for it.
        locked = self._play_lock.acquire(timeout=2)
        try:
            self._play_gen += 1
            self._leave_radio()
            if self.mpv.available():
                self.mpv.stop()
        finally:
            if locked:
                self._play_lock.release()
        return self.status()

    # On the card, for a backend or a box that starts again: a source stopped
    # on purpose stays off (self.stop_marker). Holds the boot and the
    # time.monotonic() of the Stop, a clock that starts over with each boot.
    BOOT_ID = Path("/proc/sys/kernel/random/boot_id")

    def note_stop(self) -> None:
        self.stopped_at = time.monotonic()
        try:
            self.stop_marker.write_text(f"{self.BOOT_ID.read_text().strip()} {self.stopped_at}")
        except OSError:
            return
        # Stop, then the plug: it has to be on the card at once, but the sound
        # doesn't wait for that.
        threading.Thread(target=self._sync_stop, name="stop-sync", daemon=True).start()

    def _sync_stop(self) -> None:
        for path in (self.stop_marker, self.stop_marker.parent):
            try:
                fd = os.open(path, os.O_RDONLY)
            except OSError:
                return  # something plays again
            try:
                os.fsync(fd)
            except OSError:
                pass
            finally:
                os.close(fd)

    def recall_stop(self) -> None:
        """At a backend start."""
        try:
            boot, _, at = self.stop_marker.read_text().partition(" ")
        except (OSError, ValueError):
            return
        try:
            same = boot == self.BOOT_ID.read_text().strip()
            self.stopped_at = float(at) if same else time.monotonic()
        except (OSError, ValueError):  # cut short by a power cut: still a Stop
            self.stopped_at = time.monotonic()

    def stopped(self) -> bool:
        """The user's Stop was the last word."""
        return self.stopped_at > self.mpv.loaded_at

    def is_radio(self) -> bool:
        """A live source by what mpv sees too: a pasted address may be a file."""
        if not self._is_live() or self._on_radio_fifo({"path": self.mpv.get_property_safe("path")}):
            return False
        # A size alone says little: an HLS station's is that of its playlist.
        ask = self.mpv.get_property_safe
        return not (ask("file-size") and ask("seekable") is True and ask("partially-seekable") is False)

    def cut_off(self) -> bool:
        """A live source whose connection is gone for good: mpv holds its last
        moment (--keep-open), which reads as paused, not as idle."""
        return self.mpv.get_property_safe("eof-reached", False) is True and self.is_radio()

    def note_spot(self) -> None:
        """Where playback is, for a resume in place, also with no page open."""
        path = self.mpv.get_property_safe("path")
        if isinstance(path, str) and not self.mpv.get_property_safe("idle-active", True):
            self._spot = {"source": self.saved_state().get("source"), "path": self._real_path(path),
                          "position": self.mpv.get_property_safe("time-pos")}

    # Mute all (the speaker icon next to the main volume). Mirrored in a /run
    # marker: mpv outlives a backend restart, and a fresh backend that thought
    # "unmuted" would otherwise have nothing to go by. A reboot clears it.
    MUTE_MARKER = Path("/run/audio-player/muted")
    muted = MUTE_MARKER.exists()
    _mute_pid: object = None

    # Gains on top of the volume (dB, added up): mpv's volume-gain, a stage of
    # its own ahead of every output. The slider, the speaker's volume and
    # player.yaml never see it, so a fade costs no SD writes.
    _gains: dict[str, float] = {}
    _gain_stale = False

    loudness = None  # Loudness, wired in backend.main

    def gain(self, part: str) -> float:
        return self._gains.get(part, 0.0)

    def set_gain(self, part: str, db: float) -> None:
        """One contribution ("fade", ...); 0 removes it. Does nothing on an mpv
        older than 0.38 (Bookworm), where a fade becomes a plain start or stop."""
        gains = {k: v for k, v in {**self._gains, part: round(float(db), 1)}.items() if v}
        if gains == self._gains:
            return
        self._gains = gains
        self._apply_gain()

    def _apply_gain(self) -> None:
        self._gain_stale = False
        try:
            if self.mpv.available() and self.mpv.version() >= (0, 38):
                self.mpv.set_property("volume-gain", max(-96.0, min(12.0, sum(self._gains.values()))))
        except (MpvError, OSError):
            self._gain_stale = True  # busy or restarting: enforce_mute() does it

    def play_chime(self, path: Path) -> None:
        """The alarm's own sound, over and over. Not saved as the last source:
        a reboot must not bring a chime back."""
        self._make_ready()
        self._leave_radio()
        self._load_single(str(path), "loop-file=inf")
        self.mpv.pause(False)

    def set_mute(self, muted: bool) -> dict:
        """Every output at once: mpv's own mute, upstream of all of them. Kept
        here too, so an mpv restart (an output change) does not unmute."""
        self.muted = bool(muted)
        try:
            if self.muted:
                self.MUTE_MARKER.touch()
            else:
                self.MUTE_MARKER.unlink(missing_ok=True)
        except OSError:
            pass
        if self.mpv.available():
            self.mpv.set_property("mute", self.muted)
        return self.status()

    def enforce_mute(self) -> None:
        """Mute a *restarted* mpv again (it starts unmuted). Only once per mpv
        process: checked every tick, it undid the FM seek/scan mute that hides
        the sweep, and the channel test's unmute of its tone."""
        if not self.mpv.available():
            return
        pid = self.mpv.get_property_safe("pid")
        if pid is None or pid == self._mute_pid:
            if self._gain_stale:
                self._apply_gain()
            return
        if self.loudness is not None:
            self.loudness.apply()
        self._apply_gain()  # a new mpv starts at 0 dB; a new backend forgot an old fade
        if self.muted and not self.mpv.get_property_safe("mute", False):
            self.mpv.set_property("mute", True)
        self._mute_pid = pid  # last: mpv may have been too busy for one of these

    # When someone last set the volume by hand (time.monotonic()); an alarm that
    # is still rising leaves it at that.
    volume_set_at = 0.0
    # When the user last chose something to play (page, MQTT, the box's button).
    picked_at = 0.0

    def fade_factor(self) -> float:
        """How far a running fade holds the volume down, on the slider's scale
        (mpv's volume is cubic: 60 dB per factor of ten)."""
        return round(10 ** (min(0.0, self._gains.get("fade", 0.0)) / 60), 3)

    def heard_volume(self) -> int:
        return int(round(self._volume_config() * self.fade_factor()))

    def set_volume(self, volume: int, by_hand: bool = True) -> dict:
        """by_hand: a person's choice. It is what they hear at once: a running
        fade ends (after the new level is in place, so nothing jumps up)."""
        status = self._set_volume(volume)
        if by_hand:
            self.volume_set_at = time.monotonic()
            if self._gains.get("fade"):
                self.set_gain("fade", 0.0)
                status = self.status()
        return status

    def _set_volume(self, volume: int) -> dict:
        volume = max(0, min(100, volume))
        mac = self._cfg_get("bluetooth.primary_mac")
        # Serialised: the read-back below must see this write and not a later one.
        with self._volume_lock:
            if self._wired_output_on():
                # A wired output on: mpv's volume moves every output. Its own key,
                # outputs.wired_volume (mpv_daemon.sh starts mpv at it), so a
                # speaker's level in audio.volume never becomes an mpv level.
                self._cfg_set("outputs.wired_volume", str(volume))
                if self.mpv.available():
                    self.mpv.set_volume(volume)
            else:
                self._cfg_set("audio.volume", str(volume))
                if self._volume_follow_enabled():
                    self._forget_stale_refusal(mac)
                    self._set_speaker_or_software(mac, volume)
                elif self.mpv.available():
                    self.mpv.set_volume(volume)
        # Outside the volume lock: apply_main takes the outputs' own, whose
        # check asks main_on_speaker() (no lock) and never this one.
        if self.on_main_volume is not None:
            try:
                self.on_main_volume()
            except Exception as exc:  # noqa: BLE001 - the level is saved; the check retries
                print(f"main volume: {exc}", flush=True)
        return self.status()

    def main_on_speaker(self) -> bool:
        """The main volume is the Bluetooth speaker's own (AVRCP), mpv at 100 %."""
        if self._wired_output_on() or not self._volume_follow_enabled():
            return False
        mac = self._cfg_get("bluetooth.primary_mac")
        return bool(mac) and str(self._cfg_get("audio.speaker_volume_mac") or "") == mac and self._volume_ignored_by != mac

    def desired_mpv_volume(self) -> int:
        """mpv's level when the FM transmitter goes off (mpv_daemon.sh's rule)."""
        return 100 if self.main_on_speaker() else self._volume_config()

    def _set_speaker_or_software(self, mac, volume: int) -> None:
        if self._volume_ignored_by == mac or not mac:
            if self.mpv.available():
                self.mpv.set_volume(volume)
            return
        already = str(self._cfg_get("audio.speaker_volume_mac") or "") == mac
        target = volume if already else min(volume, SAFE_SPEAKER_LEVEL)
        result = self._write_speaker_volume(mac, target)
        if result == "ignored":
            self._use_software_volume(mac)
            return
        if result == "unknown" and speaker_has_remote_volume(mac) is False:
            # No AVRCP volume at all (IKEA KALLSUP): the write can't land, and
            # until now the slider then did nothing. mpv is the only volume there is.
            if self.mpv.available():
                self.mpv.set_volume(volume)
            return
        if result == "ok":
            self._cfg_set("audio.volume", str(target))
            self._last_hw_volume = (mac, target)
            self._cfg_set("audio.speaker_volume_mac", mac)
            self._full_software_level()

    def _write_speaker_volume(self, mac, level: int) -> str:
        """Set the speaker's own volume and read it back: ok, ignored or unknown.

        BlueZ reflects an accepted write in this property, so "ok" means the speaker
        was told, and a speaker that acknowledges without acting still passes. Only
        a real reading that disagrees counts as refusal: no reading at all (the link
        just went, say) proves nothing and must not condemn the speaker.
        """
        if not set_hw_volume(mac, level):
            return "unknown"
        seen = None
        for _ in range(5):
            time.sleep(0.2)
            hw = read_hw_volume(mac)
            if hw is None:
                continue
            seen = hw
            if abs(hw - level) <= 1:
                return "ok"
        return "ignored" if seen is not None else "unknown"

    def _use_software_volume(self, mac) -> None:
        self._volume_ignored_by = mac
        self._volume_ignored_at = time.monotonic()
        self._cfg_set("audio.speaker_volume_mac", "")
        if self.mpv.available():
            self.mpv.set_volume(self._cfg_number("audio.volume", 80))

    def _forget_stale_refusal(self, mac) -> None:
        # Worth asking again from time to time: the refusal may have been a one-off.
        if (
            self._volume_ignored_by == mac
            and time.monotonic() - self._volume_ignored_at > VOLUME_REPROBE_S
        ):
            self._volume_ignored_by = None

    def _full_software_level(self) -> None:
        if self.mpv.available():
            self.mpv.set_volume(100)

    def _enter_speaker_volume(self, mac, hw: int) -> bool:
        """One volume, in one place: the speaker's, with mpv at full level.

        Attenuating in both would make the slider drop twice as fast, and throw away
        resolution in software for nothing. audio.speaker_volume_mac records that a
        speaker has taken over, so only the first time brings it down to a safe
        level: raising mpv alone would be a sudden jump in loudness. mpv_daemon.sh
        reads the same key, so a restart keeps the level of whichever speaker it is.
        """
        if str(self._cfg_get("audio.speaker_volume_mac") or "") == mac:
            current = self.mpv.get_property_safe("volume") if self.mpv.available() else None
            if current is not None and current < 100:
                self._full_software_level()
            return False
        # A freshly created transport can report 0 before the speaker says
        # anything (Go 3 after a profile reconnect); taking over at 0 would play
        # silent until the slider moved. Below a few %, start from the safe level.
        target = SAFE_SPEAKER_LEVEL if hw < 5 else min(hw, SAFE_SPEAKER_LEVEL)
        result = self._write_speaker_volume(mac, target)
        if result == "ignored":
            self._use_software_volume(mac)
        elif result == "ok":
            self._cfg_set("audio.volume", str(target))
            self._last_hw_volume = (mac, target)
            self._cfg_set("audio.speaker_volume_mac", mac)
            self._full_software_level()
            return True
        return False

    def set_volume_follow(self, enabled: bool) -> dict:
        with self._volume_lock:
            self._cfg_set("audio.volume_follow_hardware", "true" if enabled else "false")
            self._volume_ignored_by = None
            if not enabled:
                mac = self._cfg_get("bluetooth.primary_mac")
                took_over = bool(mac) and str(self._cfg_get("audio.speaker_volume_mac") or "") == mac
                self._cfg_set("audio.speaker_volume_mac", "")
                hw = read_hw_volume(mac) if took_over else None
                if hw is not None and self.mpv.available():
                    # Leaving the speaker where sync put it (20 % on takeover) capped
                    # the slider: mpv was already at 100. Move the level into mpv
                    # first, so nothing gets louder, then give the speaker full range.
                    self.mpv.set_volume(hw)
                    self._cfg_set("audio.volume", str(hw))
                    if set_hw_volume(mac, 100):
                        self._last_hw_volume = (mac, 100)
                    return self.status()
                current = self.mpv.get_property_safe("volume") if self.mpv.available() else None
                if current is not None:
                    self._cfg_set("audio.volume", str(int(current)))
        return self.status()

    def _settling(self, mac, hw: int | None) -> bool:
        """True for the first seconds of a link the volume was never read on.

        A speaker comes back at a level of its own and may report it more than
        once. That is not somebody pressing its buttons: taken for that, it
        replaced the user's level, and the music came back loud (Boombox 3 after
        a crash of the Bluetooth chip, 2026-12-27).
        """
        link = transport_path_for_mac(mac) if mac and hw is not None else None
        now = time.monotonic()
        if link != self._volume_link:
            self._volume_link = link
            self._link_settled_at = now + LINK_SETTLE_S
        return link is not None and now < self._link_settled_at

    def note_speaker_level(self, mac: str, level: int) -> None:
        """The user set the speaker's own level (Sound Processing), perhaps while
        its link is still settling: that is the one to keep."""
        self._speaker_levels[mac] = level

    def _put_level_back(self, mac, hw: int, want: int) -> None:
        if abs(hw - want) < 2:
            return
        done = set_hw_volume(mac, want)
        print(f"volume: {mac} came back at {hw}, {'put back to' if done else 'could not be put back to'} {want}", flush=True)

    def _keep_speaker_level(self, mac, hw: int, settling: bool) -> None:
        """The same where the main volume isn't the speaker's (it plays next to
        a wired output, or follow is off): the level it had on its last link."""
        want = self._speaker_levels.get(mac)
        if settling and want is not None:
            self._put_level_back(mac, hw, want)
        else:
            self._speaker_levels[mac] = hw

    def watch_speaker_level(self) -> None:
        """Runs for ever in a thread of its own. Without it a level was only
        looked at while a page was open, or every 15 s."""
        dbus_bluez.on_transport = self._link_wake.set
        while True:
            try:
                self.sync_hw_volume_if_enabled()
            except Exception as exc:  # noqa: BLE001 - never lose the thread
                print(f"volume: {exc}", flush=True)
            settling = time.monotonic() < self._link_settled_at
            if self._link_wake.wait(0.5 if settling else 5.0):
                self._link_wake.clear()
                time.sleep(0.05)  # a burst of signals is one change

    def sync_hw_volume_if_enabled(self) -> None:
        # Speaker buttons move the slider. A speaker that turned out to ignore volume
        # commands keeps the old arrangement: buttons adopted into software, and only
        # on an actual change, since such a speaker can report a fixed value (a static
        # one must never override the slider).
        # This is the status path: never wait out a slider write's read-back.
        if not self._volume_lock.acquire(blocking=False):
            return
        try:
            mac = self._cfg_get("bluetooth.primary_mac")
            hw = read_hw_volume(mac)
            settling = self._settling(mac, hw)
            if hw is None:
                return
            if not self._volume_follow_enabled():
                self._keep_speaker_level(mac, hw, settling)
                return
            if self._volume_ignored_by not in (None, mac):
                self._volume_ignored_by = None
            # A takeover just changed the level, so this reading is out of date.
            if self._volume_ignored_by != mac and self._enter_speaker_volume(mac, hw):
                return
            ignored = self._volume_ignored_by == mac
            if settling and not ignored and str(self._cfg_get("audio.speaker_volume_mac") or "") == mac:
                want = self._cfg_number("audio.volume", 80)
                self._put_level_back(mac, hw, want)
                self._last_hw_volume = (mac, want)
                return
            last_mac, last_hw = getattr(self, "_last_hw_volume", (None, None))
            self._last_hw_volume = (mac, hw)
            if last_mac != mac or last_hw is None or hw == last_hw:
                return
            current = self._cfg_number("audio.volume", 80)
            if abs(hw - current) < 2:
                return
            self._cfg_set("audio.volume", str(hw))
            if ignored and self.mpv.available():
                self.mpv.set_volume(hw)
        finally:
            self._volume_lock.release()

    def scan_usb(self) -> list[dict]:
        tracks: list[dict] = []
        if not self.usb_mount.is_dir():
            self._save_usb_cache(tracks)
            return tracks
        for path in sorted(self.usb_mount.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() not in AUDIO_EXTENSIONS:
                continue
            tracks.append(
                {
                    "path": str(path),
                    "name": display(path.name),
                    "relative": str(path.relative_to(self.usb_mount)),
                }
            )
        self._save_usb_cache(tracks)
        return tracks

    def list_usb(self) -> list[dict]:
        if self.usb_cache_file.exists():
            return json.loads(self.usb_cache_file.read_text()).get("tracks") or []
        return self.scan_usb()

    def saved_state(self) -> dict:
        try:
            return json.loads(self.state_file.read_text())
        except (OSError, json.JSONDecodeError):
            return {}

    def resume_last(self) -> dict | None:
        # Under the play lock: the outputs thread resumes after a card change,
        # and a user's play at the same moment must not interleave with it.
        with self._play_lock:
            source = self.saved_state().get("source")
            spot = self._spot if self._spot and self._spot.get("source") == source else None
            self._resuming = threading.get_ident()
            try:
                result = self._resume_last(spot)
            finally:
                self._resuming = None
            if result is not None and spot and source in LOCAL_QUEUE_SOURCES:
                pos = spot.get("position")
                if isinstance(pos, (int, float)) and pos > 3:
                    for _ in range(15):  # refused until the file is open
                        try:
                            self.mpv.command("seek", pos, "absolute")
                            break
                        except MpvError:
                            time.sleep(0.2)
            return result

    @staticmethod
    def _real_path(path: str) -> str:
        """mpv's path, with a non-UTF-8 file's tmpfs symlink resolved back."""
        if path.startswith(str(LINK_DIR) + "/"):
            try:
                return os.readlink(path)
            except OSError:
                pass
        return path

    def recording_active(self) -> bool:
        return bool(self.recorder and self.recorder.status().get("active"))

    def snapshot(self) -> dict:
        """What plays, where and how loud, for restore()."""
        s = self.status()
        m = s["mpv"]
        playing = bool(m.get("running")) and not m.get("idle")
        parent = self.mpv.get_property_safe("playlist-path") if playing else None
        return {
            "saved": s["saved"],
            "playing": playing,
            "paused": playing and bool(m.get("paused")),
            "live": s["live"],
            "path": self._real_path(m["path"]) if isinstance(m.get("path"), str) else None,
            "playlist_path": parent if isinstance(parent, str) else None,
            "position": m.get("position"),
            "volume": s["volume_config"],
            "muted": s["muted"],
        }

    def restore(self, before: dict) -> None:
        """The source of a snapshot() again, at the same entry and second, still
        paused if it was. Volume, FM and live inputs are the caller's."""
        self._put_state(before["saved"])
        if not before["playing"]:
            return
        if before["paused"]:
            self.set_gain("restore", -96)  # it has to play to get there: unheard
        try:
            saved, pos = before["saved"], before["position"]
            if saved.get("source") == "recording" and saved.get("path"):
                self.play_recording(Path(saved["path"]), saved.get("meta"))
            else:
                self._resume_last({**before, "source": saved.get("source")})
            gen = self._play_gen
            if not before["live"] and isinstance(pos, (int, float)) and pos > 3:
                for _ in range(40):  # a web link may still be opening
                    if self._play_gen != gen:
                        return
                    try:
                        self.mpv.command("seek", pos, "absolute")
                        break
                    except MpvError:
                        time.sleep(0.5)
            if before["paused"] and self._play_gen == gen:
                self.mpv.pause(True)
        finally:
            self.set_gain("restore", 0.0)

    def _resume_last(self, spot: dict | None = None) -> dict | None:
        # A saved "radio" falls through to None on purpose: RadioService brings
        # back a session that was interrupted, and resuming the last online
        # stream instead would swap the listener's source behind their back.
        saved = self.saved_state()
        source = saved.get("source")
        if source == "cast":
            return self.status() if self.cast is not None and self.cast.resume() else None
        if source == "stream" and saved.get("url"):
            return self.play_url(saved["url"], meta=saved.get("meta") or {})
        if source == "link" and saved.get("url"):
            return self.play_link(saved["url"], meta=saved.get("meta") or {})
        if source == "link_playlist" and self.links:
            meta = saved.get("meta") or {}
            playlist = self.links.get_playlist(meta.get("playlist_id", ""))
            if playlist:
                links = self.links.playlist_links(playlist["id"])
                at = {spot.get("path"), spot.get("playlist_path")} if spot else set()
                return self.play_link_playlist(
                    links,
                    meta,
                    start=next((i for i, l in enumerate(links) if f"ytdl://{l['url']}" in at), None),
                    shuffle=playlist["shuffle"],
                    loop=playlist["loop"],
                )
        if source == "usb_folder":
            meta = saved.get("meta") or {}
            try:
                return self.play_folder(
                    meta.get("folder_source", "usb"),
                    meta.get("folder_path", ""),
                    recursive=bool(meta.get("recursive")),
                    shuffle=bool(meta.get("shuffle")),
                    loop=bool(meta.get("loop")),
                    start_path=spot["path"] if spot else None,
                )
            except ValueError:
                return None
        if source == "file_playlist" and self.file_playlists:
            meta = saved.get("meta") or {}
            playlist = self.file_playlists.get(meta.get("playlist_id", ""))
            if playlist and playlist["paths"]:
                start = None
                if spot:
                    try:
                        start = playlist["paths"].index(spot["path"])
                    except ValueError:
                        start = None
                try:
                    return self.play_file_queue(
                        playlist["paths"], meta, source="file_playlist", start=start,
                        shuffle=playlist["shuffle"], loop=playlist["loop"],
                    )
                except ValueError:
                    return None
        if source == "usb" and saved.get("path"):
            path = Path(saved["path"])
            if path.is_file():
                return self.play_file(str(path))
        if source == "recording" and saved.get("path"):
            path = Path(saved["path"])
            if path.is_file():
                return self.play_recording(path, saved.get("meta"))
        return None

    def status(self) -> dict:
        mpv_status = self.mpv.status() if self.mpv.available() else {"running": False, "idle": True}
        saved = self.saved_state()
        if mpv_status.get("running") and not mpv_status.get("idle") and isinstance(mpv_status.get("path"), str):
            self._spot = {
                "source": saved.get("source"),
                "path": self._real_path(mpv_status["path"]),
                "position": mpv_status.get("position"),
            }
        follow = self._volume_follow_enabled()
        mac = self._cfg_get("bluetooth.primary_mac")
        # Not on FM: radio.py pins a 256 KB back buffer for the tuner's raw PCM
        # (tiny packets cost ~3x their size; the rewind sizing would take that
        # to the 96 MB cap). Radio is live but has no rewind.
        if mpv_status.get("running") and not mpv_status.get("idle") and not self._on_radio_fifo(mpv_status):
            self.apply_rewind(mpv_status)
        return {
            "mpv": mpv_status,
            "saved": saved,
            "eq": self.eq.active_preset(),
            "volume_config": self._volume_config(),
            # Below 1 while an alarm rises or the sleep timer fades out.
            "volume_fade": self.fade_factor(),
            # The FM transmitter on: mpv's volume is a fixed 100, the slider is
            # volume_config (or the speaker's own) and never reaches FM.
            "volume_split": main_volume.split(),
            "muted": self.muted,
            "volume_follow_hardware": follow,
            "hw_volume": read_hw_volume(mac) if follow else None,
            "speaker_ignores_volume": follow and self._volume_ignored_by == mac,
            # False: connected, but the speaker has no remote volume (use mpv's).
            "speaker_remote_volume": speaker_has_remote_volume(mac) if follow else None,
            "usb_mount": str(self.usb_mount),
            "usb_mounted": self._usb_is_mounted(),
            "live": bool(mpv_status.get("running")) and not mpv_status.get("idle") and self._is_live(saved),
            "rewind_minutes": self.rewind_minutes(),
            "live_lead_s": LIVE_LEAD_S,
            "recording": self.recorder.status() if self.recorder else {"active": False},
            **self.rewind_info(),
        }

    def _usb_is_mounted(self) -> bool:
        # Not `findmnt --target`: it answers with the mount *containing* the
        # path, so an empty /media/usb on the SD card read as mounted (rc 0, the
        # root filesystem) — and it forked a process on every 1 Hz status.
        return os.path.ismount(self.usb_mount)

    def _wired_output_on(self) -> bool:
        return wired.active(self._cfg_get)

    def _volume_config(self) -> int:
        key, default = ("outputs.wired_volume", 60) if self._wired_output_on() else ("audio.volume", 80)
        return max(0, min(100, self._cfg_number(key, default)))

    def _volume_follow_enabled(self) -> bool:
        # Wired output: no speaker volume to follow; mpv's is the volume.
        if self._wired_output_on():
            return False
        return str(self._cfg_get("audio.volume_follow_hardware") or "false").lower() in (
            "true",
            "1",
            "yes",
        )

    def _resolve_usb_path(self, path: str) -> Path:
        file_path = Path(path).expanduser()
        if not file_path.is_absolute():
            file_path = (self.usb_mount / file_path).resolve()
        else:
            file_path = file_path.resolve()
        # Allow the USB mount and any network drive (mounted under /media/net).
        roots = [self.usb_mount.resolve(), Path("/media/net")]
        if not any(file_path == r or file_path.is_relative_to(r) for r in roots):
            allowed = ", ".join(str(r) for r in roots)
            raise ValueError(f"path must be under a media mount ({allowed})")
        if not file_path.is_file():
            raise ValueError(f"file not found: {path}")
        return file_path

    def _ensure_mpv(self) -> None:
        """Guarantee a usable mpv IPC socket, repairing it when possible.

        mpv_daemon.sh exits when no Bluetooth sink was up at its start and
        systemd only retries on a ~2 min cycle, so the socket is routinely
        missing long after a speaker connected. This used to raise
        immediately — which also shadowed ensure_playback_ready() on the play
        path, the very routine that knows how to fix it.
        """
        if self.mpv.available():
            return
        mac = str(self._cfg_get("bluetooth.primary_mac") or "").strip()
        if not mac:
            raise MpvError("no Bluetooth speaker set — pair one first")
        # Restarting without a link just burns the timeout: mpv would wait for
        # a sink and exit again. Report the real cause instead.
        if not bt_connected(mac):
            raise MpvError(
                f"no Bluetooth speaker connected ({mac}) — connect one, then play"
            )
        if not restart_mpv_service(self.mpv):
            raise MpvError(
                "mpv IPC socket missing — audio-player-mpv.service failed to start"
            )

    def _write_state(self, **fields) -> dict:
        state = {
            "updated_at": datetime.now(timezone.utc).isoformat(),
            **fields,
        }
        self._put_state(state)
        return self.status()

    def _put_state(self, state: dict) -> None:
        # A station that is tried again every minute writes nothing new.
        if {**self.saved_state(), "updated_at": 0} == {**state, "updated_at": 0}:
            return
        self.state_dir.mkdir(parents=True, exist_ok=True)
        # Replaced, not rewritten in place: a power cut mid-write left an empty
        # file, and resume-on-boot with it.
        tmp = self.state_file.with_suffix(".json.part")
        tmp.write_text(json.dumps(state, indent=2) + "\n")
        tmp.replace(self.state_file)

    def _save_usb_cache(self, tracks: list[dict]) -> None:
        self.state_dir.mkdir(parents=True, exist_ok=True)
        self.usb_cache_file.write_text(
            json.dumps({"tracks": tracks, "updated_at": datetime.now(timezone.utc).isoformat()}, indent=2)
            + "\n"
        )