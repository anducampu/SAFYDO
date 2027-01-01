"""Song history: what the radio played, and the songs the user liked.

Looks at the playing station (or FM) every few seconds. A title counts once it
has been on for a while and looks like a song: stations also send adverts,
slogans, ids and their own name through the same field. Files and web links are
left out, they can be found again anyway.

The list lives in memory and is added to a file every few minutes, so a song
costs the SD card next to nothing (a power cut loses those few minutes). Likes
are saved at once.
"""

from __future__ import annotations

import json
import os
import re
import threading
import time
from collections import deque
from pathlib import Path
from typing import Any, Callable

from backend.textsafe import display

LOOK_S = 5.0
HEARD_S = 20.0  # shorter: zapping through stations, or a jingle
FLUSH_S = 600.0
MAX_SONGS = 1000
MAX_LIKED = 2000
CLOCK_JUMP_S = 60.0  # between two looks: the box got the time from the network (no clock of its own)
SAME_SONG_S = 900.0  # the same title again within this: the station repeated itself

_AD_RE = re.compile(r"\b(ad|ads|spot|jingle|advert\w*|reclam\w*|werbung|publicit\w*)\W*\d*", re.I)


def letters(text: str) -> str:
    return "".join(c for c in text.casefold() if c.isalnum())


def _is_station(part: str, stations: list[str]) -> bool:
    """The station's own name: the same, or one in the other when long enough
    that it can't be chance (the band Kiss does play on Kiss FM)."""
    p = letters(part)
    if re.search(r" on [\w-]+(\.[\w-]+)+$", part):  # "Classic Vinyl on walmradio.com"
        return True
    return any(p == s or (min(len(p), len(s)) >= 8 and (p in s or s in p)) for s in stations)


def song(raw: Any, stations: list[str]) -> str:
    """The song in a station's title field as "Artist - Title", or ""."""
    text = display(raw, 200).strip()
    if "~" in text:  # title~artist~album~year
        text = " - ".join(p for p in text.split("~")[:2] if p.strip())
    names = [n for n in map(letters, stations) if n]
    parts = [p.strip(" -|") for p in re.split(r"\s+[-–—]\s+", " ".join(text.split()))]
    parts = [p for p in parts if letters(p)]
    kept = list(parts)
    while kept and _is_station(kept[0], names):
        kept.pop(0)
    while kept and _is_station(kept[-1], names):
        kept.pop()
    if not kept or "://" in text or _AD_RE.fullmatch(" ".join(kept)):
        return ""
    if len(kept) == 1:
        # "Title by Artist - Station"; anything else is a slogan or a show
        return kept[0] if len(parts) > 1 and " by " in kept[0] else ""
    if letters(kept[0]) == letters(kept[1]) or re.fullmatch(r"\d{4,}", kept[0]):
        return ""
    return " - ".join(kept)


def clean(x: dict) -> dict:
    """One stored song, checked: from our own files or from a backup."""
    title = display(x["title"], 200).strip()
    at = int(x["at"])
    if not title or not 0 < at < 1 << 40:
        raise ValueError("song")
    return {"at": at, "title": title, "station": display(x.get("station"), 80)}


class Songs:
    def __init__(self, player, state_dir: Path, enabled: Callable[[], bool], clock: Callable[[], float] = time.time) -> None:
        self.player, self.enabled, self._clock = player, enabled, clock
        self.file = state_dir / "songs.jsonl"
        self.liked_file = state_dir / "songs_liked.json"
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._now: dict | None = None  # {"title", "station", "since", "noted"}
        self._looked = 0.0
        self._unsaved: list[dict] = []
        self._flushed = time.monotonic()
        self.changed = 0
        self._recent: deque[dict] = deque(self._load(), maxlen=MAX_SONGS)
        self._liked: dict[str, dict] = {}
        try:
            for x in json.loads(self.liked_file.read_text()):
                one = clean(x)
                self._liked[letters(one["title"])] = one
        except (OSError, ValueError, TypeError, KeyError):
            pass

    def _load(self) -> list[dict]:
        out = []
        try:
            lines = self.file.read_text(errors="replace").splitlines()
        except OSError:
            return []
        for line in lines[-MAX_SONGS:]:
            try:
                out.append(clean(json.loads(line)))
            except (ValueError, TypeError, KeyError):
                continue  # cut off by a power failure
        if len(lines) > MAX_SONGS * 2:
            self._replace(self.file, "".join(json.dumps(x) + "\n" for x in out))
        return out

    @staticmethod
    def _replace(path: Path, text: str) -> None:
        tmp = path.with_name(path.name + ".part")
        with open(tmp, "w") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        tmp.replace(path)

    # --- what is on ------------------------------------------------------------

    def _playing(self) -> tuple[str, str]:
        """(song, station) of the radio that plays now; ("", "") for anything else."""
        mpv = self.player.mpv
        if not mpv.available() or mpv.get_property_safe("idle-active", True) or mpv.get_property_safe("pause", False):
            return "", ""
        radio = self.player.radio
        if radio is not None and radio.listening:
            name = display(radio.display_name(), 80)
            rds = radio.rds.snapshot()
            plus = rds.get("rt_plus") or {}
            text = f"{plus['artist']} - {plus['title']}" if plus.get("artist") and plus.get("title") else rds.get("rt")
            return song(text, [name, rds.get("ps") or ""]), name
        saved = self.player.saved_state()
        if saved.get("source") != "stream" or not self.player._is_live(saved):
            return "", ""
        meta = mpv._metadata_dict()
        icy = meta.get("icy-name") or ""
        name = display((saved.get("meta") or {}).get("name") or icy, 80)
        text = meta.get("StreamTitle") or meta.get("icy-title")
        if not text and meta.get("artist") and meta.get("title"):  # Ogg, Opus and HLS stations
            text = f"{meta['artist']} - {meta['title']}"
        return song(text, [name, icy]), name

    def look(self) -> None:
        if not self.enabled():
            self._now = None
            return
        title, station = self._playing()
        now = self._clock()
        with self._lock:
            seen = self._now
            if seen is not None and not seen["noted"] and not 0 <= now - self._looked <= CLOCK_JUMP_S:
                seen = None  # its start was on the old time: counted anew
            self._looked = now
            if not title:
                self._now = None
            elif seen is None or (seen["title"], seen["station"]) != (title, station):
                self._now = {"title": title, "station": station, "since": now, "noted": False}
            elif not seen["noted"] and now - seen["since"] >= HEARD_S:
                seen["noted"] = True
                self._note({"at": int(seen["since"]), "title": title, "station": station})
        if time.monotonic() - self._flushed >= FLUSH_S:
            self.flush()

    def _note(self, one: dict) -> None:
        for old in reversed(self._recent):
            if one["at"] - old["at"] > SAME_SONG_S:
                break
            if (old["title"], old["station"]) == (one["title"], one["station"]):
                return
        self._recent.append(one)
        self._unsaved.append(one)
        self.changed += 1

    def flush(self) -> None:
        with self._lock:
            self._flushed = time.monotonic()
            if not self._unsaved:
                return
            with open(self.file, "a+b") as fh:
                if fh.tell():
                    fh.seek(-1, os.SEEK_END)
                    if fh.read(1) != b"\n":  # a line cut off by a power failure
                        fh.write(b"\n")
                fh.write("".join(json.dumps(x) + "\n" for x in self._unsaved).encode())
            self._unsaved = []

    # --- for the page ----------------------------------------------------------

    def status(self) -> dict | None:
        """In every status frame: the song that is on, for the heart beside it."""
        if not self.enabled():
            return None
        now = self._now
        return {
            "title": now["title"] if now else "", "station": now["station"] if now else "",
            "liked": bool(now) and letters(now["title"]) in self._liked, "changed": self.changed,
        }

    def lists(self) -> dict:
        with self._lock:
            return {
                "recent": [{**x, "liked": letters(x["title"]) in self._liked} for x in reversed(self._recent)],
                "liked": sorted(self._liked.values(), key=lambda x: -x["at"]),
            }

    def like(self, title: str, station: str, on: bool) -> None:
        one = clean({"at": self._clock(), "title": title, "station": station})
        key = letters(one["title"])
        if not key:
            raise ValueError("no title")
        with self._lock:
            liked = dict(self._liked)
            if not on:
                liked.pop(key, None)
            elif key not in liked:
                if len(liked) >= MAX_LIKED:
                    raise ValueError(f"the list of liked songs is full ({MAX_LIKED})")
                liked[key] = one
            self._replace(self.liked_file, json.dumps(list(liked.values()), indent=1))
            self._liked = liked
            self.changed += 1

    def clear(self) -> None:
        """Empties the history. Liked songs stay."""
        with self._lock:
            self.file.unlink(missing_ok=True)
            self._recent.clear()
            self._unsaved = []
            self.changed += 1

    # --- running ---------------------------------------------------------------

    def start(self) -> None:
        threading.Thread(target=self._run, daemon=True, name="song-history").start()

    def _run(self) -> None:
        last = ""
        while not self._stop.wait(LOOK_S):
            try:
                self.look()
                last = ""
            except Exception as exc:  # noqa: BLE001 - never lose the thread
                if repr(exc) != last:
                    last = repr(exc)
                    print(f"songs: {last}", flush=True)

    def stop(self) -> None:
        self._stop.set()
        self.flush()
