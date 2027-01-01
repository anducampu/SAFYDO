"""Saved playlists of local files (USB drive and network drives).

Stored in ``file_playlists.json`` as ordered absolute paths, each playlist with
its own shuffle and loop. A path is checked when it is added (it must be an
audio file under a media mount); at play time, files that went missing (a
stick swapped since) are skipped by the player.
"""

from __future__ import annotations

import json
import os
import threading
import time
import uuid
from pathlib import Path

from backend.services import files as files_svc
from backend.textsafe import display

MAX_ENTRIES = 5000
NAME_MAX = 80


class FilePlaylistError(ValueError):
    pass


def _media_roots() -> list[Path]:
    return [files_svc._usb_mount().resolve(), files_svc.NET_BASE]


def check_path(path: str) -> str:
    """An existing audio file under a media mount, as an absolute path."""
    p = Path(path)
    if not p.is_absolute():
        raise FilePlaylistError(f"not an absolute path: {display(path)}")
    p = p.resolve()
    if not any(p == r or p.is_relative_to(r) for r in _media_roots()):
        raise FilePlaylistError("files must be on the USB drive or a network drive")
    if p.suffix.lower() not in files_svc.AUDIO_EXTENSIONS:
        raise FilePlaylistError(f"not an audio file: {display(p.name)}")
    if not p.is_file():
        raise FilePlaylistError(f"file not found: {display(p.name)}")
    return str(p)


class FilePlaylists:
    def __init__(self, state_dir: Path) -> None:
        self.path = state_dir / "file_playlists.json"
        self._lock = threading.Lock()

    def _write(self, playlists: list[dict]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(playlists, indent=2, ensure_ascii=False))
        os.replace(tmp, self.path)  # atomic: a power cut leaves old or new

    def list(self) -> list[dict]:
        try:
            data = json.loads(self.path.read_text())
        except (OSError, json.JSONDecodeError):
            return []
        if not isinstance(data, list):
            return []
        out = []
        for p in data:
            if not isinstance(p, dict) or not p.get("id"):
                continue
            p.setdefault("name", "Playlist")
            p["paths"] = [x for x in p.get("paths") or [] if isinstance(x, str)]
            p.setdefault("shuffle", False)
            p.setdefault("loop", False)
            out.append(p)
        return out

    def public(self) -> list[dict]:
        """For the UI: each entry with its display name and whether it is there now."""
        result = []
        for p in self.list():
            entries = []
            for path in p["paths"]:
                pp = Path(path)
                entries.append({"path": path, "name": display(pp.name), "folder": display(pp.parent.name),
                                "available": pp.is_file()})
            result.append({**{k: v for k, v in p.items() if k != "paths"}, "name": display(p["name"]),
                           "entries": entries})
        return result

    def get(self, playlist_id: str) -> dict | None:
        return next((p for p in self.list() if p["id"] == playlist_id), None)

    def create(self, name: str, paths: list[str] | None = None) -> dict:
        name = (name or "").strip()[:NAME_MAX]
        if not name:
            raise FilePlaylistError("Give the playlist a name")
        checked = list(dict.fromkeys(check_path(x) for x in (paths or [])))[:MAX_ENTRIES]
        playlist = {
            "id": uuid.uuid4().hex[:12],
            "name": name,
            "paths": checked,
            "shuffle": False,
            "loop": False,
            "created_at": int(time.time()),
        }
        with self._lock:
            playlists = self.list()
            playlists.append(playlist)
            self._write(playlists)
        return playlist

    def add(self, playlist_id: str, paths: list[str]) -> tuple[dict, int]:
        """Append files not already in the playlist; returns it and how many were new."""
        checked = [check_path(x) for x in paths]
        with self._lock:
            playlists = self.list()
            playlist = next((p for p in playlists if p["id"] == playlist_id), None)
            if not playlist:
                raise KeyError(playlist_id)
            have = set(playlist["paths"])
            new = [x for x in dict.fromkeys(checked) if x not in have]
            if len(playlist["paths"]) + len(new) > MAX_ENTRIES:
                raise FilePlaylistError(f"a playlist holds at most {MAX_ENTRIES} files")
            playlist["paths"].extend(new)
            self._write(playlists)
        return playlist, len(new)

    def update(
        self,
        playlist_id: str,
        *,
        name: str | None = None,
        paths: list[str] | None = None,
        shuffle: bool | None = None,
        loop: bool | None = None,
    ) -> dict:
        with self._lock:
            playlists = self.list()
            playlist = next((p for p in playlists if p["id"] == playlist_id), None)
            if not playlist:
                raise KeyError(playlist_id)
            if name is not None:
                if not name.strip():
                    raise FilePlaylistError("Give the playlist a name")
                playlist["name"] = name.strip()[:NAME_MAX]
            if paths is not None:
                # Reorder or remove only: anything new comes through add(),
                # which checks it. A file that went missing may stay.
                known = set(playlist["paths"])
                unknown = [x for x in paths if x not in known]
                if unknown:
                    raise FilePlaylistError("use add to put new files in a playlist")
                playlist["paths"] = list(dict.fromkeys(paths))
            if shuffle is not None:
                playlist["shuffle"] = bool(shuffle)
            if loop is not None:
                playlist["loop"] = bool(loop)
            self._write(playlists)
        return playlist

    def delete(self, playlist_id: str) -> bool:
        with self._lock:
            playlists = self.list()
            kept = [p for p in playlists if p["id"] != playlist_id]
            if len(kept) == len(playlists):
                return False
            self._write(kept)
        return True
