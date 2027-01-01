"""What the LCD plate says about the music, and where Left and Right lead.

Left / Right step through whatever is playing: stations (all or favorites), the
folder or playlist, the files beside a single file, the web links. No FM: the
plate never shares the header with a tuner (gpio_boards.py).
Kept apart from main.py so it can be tested; `play` holds the routes the web
page uses, so a key press and a click do the same.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Callable

from backend.services.player import AUDIO_EXTENSIONS
from backend.textsafe import display

QUEUES = ("usb_folder", "file_playlist", "link_playlist")


def _stem(path: str) -> str:
    return display(Path(path).stem, 120)


def _letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


class LcdMedia:
    def __init__(self, player, links: Callable[[], list[dict]], play: dict[str, Callable],
                 recording: Callable[[], bool], idle: Callable[[], tuple[str, str]],
                 favorites_only: Callable[[], bool]) -> None:
        self.player, self.links, self.play = player, links, play
        self.recording, self.idle, self.favorites_only = recording, idle, favorites_only

    # --- what it says ---------------------------------------------------------

    def _playing(self) -> bool:
        mpv = self.player.mpv
        return mpv.available() and not mpv.get_property_safe("idle-active", True)

    def view(self) -> dict:
        out = {"volume": self.player.heard_volume()}
        if not self._playing():
            first, second = self.idle()
            return {**out, "state": "recording" if self.recording() else "idle", "line1": first, "line2": second}
        mpv = self.player.mpv
        paused = bool(mpv.get_property_safe("pause", False))
        muted = bool(self.player.muted)
        waiting = bool(mpv.get_property_safe("paused-for-cache", False))
        first, second = self._media_lines()
        state = (
            "recording" if self.recording() else "paused" if paused else "muted" if muted
            else "buffering" if waiting else "playing"
        )
        if paused or muted:
            second = "Paused" if paused else "Muted"
        elif waiting and not second:
            second = "Connecting..."
        return {**out, "state": state, "line1": first, "line2": second}

    def _media_lines(self) -> tuple[str, str]:
        saved = self.player.saved_state()
        source, meta = str(saved.get("source") or ""), saved.get("meta") or {}
        info = self.player.mpv.track_info(playing=True)
        title = display(info.get("title"), 160)
        if source in ("stream", "codec", "cast"):
            # without a song title mpv gives the last part of the stream's address
            if title and title == display(self.player.mpv.get_property_safe("filename"), 160):
                title = ""
            name = display(meta.get("name") or info.get("station"), 60) or title
            if _letters(title) in _letters(name) or "://" in title:  # empty, or the name again
                title = display(meta.get("genre") or next(iter(info.get("genres") or []), ""), 40)
            return name, title
        tags = self.player.mpv._metadata_dict()
        return (
            title or display(meta.get("title") or meta.get("name") or meta.get("filename"), 120),
            display(tags.get("artist"), 80) or display(meta.get("name"), 80),
        )

    # --- where the arrows lead ---------------------------------------------------

    def target(self, n: int) -> tuple[str, Callable[[], object]] | None:
        """n steps on from what plays now: (its name, a call that plays it)."""
        saved = self.player.saved_state()
        source = str(saved.get("source") or "")
        if source in QUEUES or source in ("usb", "recording", "link"):
            if not self._playing():
                return "Last played", lambda: self._resume(n)
            if source in QUEUES:
                return self._queue(n)
            if source == "link":
                return self._link(n, saved)
            return self._file(n, saved)
        return self._station(n, saved)

    def _resume(self, n: int) -> None:
        """What was on last; when it is gone (stick out, playlist deleted), a station."""
        if self.play["resume"]() is not None:
            return
        found = self._station(n, {})
        if found is None:
            raise RuntimeError("nothing to play")
        found[1]()

    def _queue(self, n: int):
        entries = self.player._queue()
        at = self.player.mpv.get_property_safe("playlist-pos", -1)
        if not entries or not isinstance(at, int) or at < 0:
            return None
        to = at + n
        if self.player.mpv.get_property_safe("loop-playlist", False) not in (False, "no", None):
            to %= len(entries)
        if not 0 <= to < len(entries):
            return None
        path = self.player._real_path(str(entries[to].get("filename") or ""))
        link = next((x for x in self.links() if path.endswith(str(x.get("url") or "\0"))), None)
        name = display(link.get("title"), 120) if link else display(entries[to].get("title"), 120) or _stem(path)
        return name, lambda: self.play["entry"](to)

    def _file(self, n: int, saved: dict):
        now = str(saved.get("path") or "")
        folder = os.path.dirname(now)
        try:
            with os.scandir(folder) as found:
                files = sorted(
                    (e.name for e in found if not e.name.startswith(".")
                     and os.path.splitext(e.name)[1].lower() in AUDIO_EXTENSIONS and e.is_file()),
                    key=str.casefold,
                )
            to = files.index(os.path.basename(now)) + n
        except (OSError, ValueError):
            return None
        if not 0 <= to < len(files):
            return None
        path = os.path.join(folder, files[to])
        kind = "recording" if saved.get("source") == "recording" else "file"
        return _stem(path), lambda: self.play[kind](path)

    def _link(self, n: int, saved: dict):
        links = [x for x in self.links() if x.get("id")]
        meta = saved.get("meta") or {}
        at = next((i for i, x in enumerate(links)
                   if x["id"] == (meta.get("link_id") or meta.get("id")) or x.get("url") == saved.get("url")), None)
        if at is None or len(links) < 2:
            return None
        found = links[(at + n) % len(links)]
        return display(found.get("title") or found.get("url"), 120), lambda: self.play["link"](found["id"])

    def _station(self, n: int, saved: dict):
        stations = self.player.list_streams(favorites_only=self.favorites_only()) or self.player.list_streams()
        if not stations:
            return None
        meta, at = saved.get("meta") or {}, None
        if saved.get("source") == "stream":
            at = next((i for i, s in enumerate(stations)
                       if (meta.get("id") and s.get("id") == meta["id"]) or s.get("url") == saved.get("url")), None)
        if at is None:
            at = -1 if n > 0 else 0
        found = stations[(at + n) % len(stations)]
        return display(found.get("name"), 60), lambda: self.play["stream"](found["id"])
