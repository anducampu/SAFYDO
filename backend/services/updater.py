"""Software update from the project's public GitHub copy. See docs/update.md.

This part looks for a version, downloads it and unpacks it beside a copy of the
running one. audio-player-update.service (scripts/self_update.sh, from the new
version) then installs it, checks that the player came up, and puts the old one
back if not. Only a newer version than the running one is ever offered, and what
is installed is the commit whose notes were shown.
"""

from __future__ import annotations

import http.client
import json
import os
import re
import shutil
import subprocess
import tarfile
import threading
import time
import urllib.error
import urllib.request
import zlib
from pathlib import Path, PurePosixPath
from typing import Callable

from backend.textsafe import display

REPO = "anducampu/SAFYDO"
UNIT = "audio-player-update.service"
VERSION_RE = re.compile(r"\d{4}\.\d{1,2}\.\d{1,2}(\.\d{1,3})?")
SHA_RE = re.compile(r"[0-9a-f]{40}")
MAX_ARCHIVE = 40 * 1024 * 1024
MAX_UNPACKED = 200 * 1024 * 1024
MAX_FILES = 5000
NEEDED_MB = 500
KEEP_CHECK_S = 3600
# Without these it is not a SAFYDO that could run, or be updated again.
MUST_HAVE = ("install.sh", "backend/main.py", "frontend/dist/index.html", "config/player.yaml",
             "scripts/self_update.sh", f"systemd/{UNIT}")


class UpdateError(ValueError):
    pass


def as_tuple(version: str) -> tuple[int, ...]:
    return tuple(int(x) for x in version.split(".")) if VERSION_RE.fullmatch(version) else ()


def read_version(root: Path) -> str:
    try:
        text = (root / "VERSION").read_text().strip()
    except OSError:
        return ""
    return text if VERSION_RE.fullmatch(text) else ""


def news(changelog: str, since: str) -> list[dict]:
    """[{"version", "notes"}] newer than `since`, newest first."""
    out: list[dict] = []
    for line in changelog.splitlines():
        if line.startswith("## "):
            version = line[3:].strip()
            if not as_tuple(version) or as_tuple(version) <= as_tuple(since):
                break
            out.append({"version": version, "notes": []})
        elif out and line.startswith("- ") and len(out[-1]["notes"]) < 40:
            out[-1]["notes"].append(display(line[2:], 300))
    return out[:20]


class _HttpsOnly(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not newurl.startswith("https://"):
            raise UpdateError("not a secure address")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url: str, limit: int, accept: str = "*/*") -> bytes:
    if not url.startswith("https://"):
        raise UpdateError("not a secure address")
    req = urllib.request.Request(url, headers={"Accept": accept, "User-Agent": "updater"})
    try:
        with urllib.request.build_opener(_HttpsOnly).open(req, timeout=20) as res:
            data = res.read(limit + 1)
    except urllib.error.HTTPError as exc:
        if exc.code in (403, 429):
            raise UpdateError("GitHub asks to wait: try again in an hour") from exc
        raise UpdateError(f"GitHub answered with an error ({exc.code})") from exc
    except (OSError, http.client.HTTPException) as exc:  # IncompleteRead: cut off halfway
        raise UpdateError("GitHub can't be reached. Is the box connected to the internet?") from exc
    if len(data) > limit:
        raise UpdateError("the download is larger than it should be")
    return data


def unpack(archive: Path, target: Path) -> None:
    """GitHub's tar.gz without its top folder. Plain files and folders only."""
    total = count = 0
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for m in tar:
                parts = PurePosixPath(m.name).parts[1:]
                if not parts or m.isdir() or m.type == tarfile.XGLTYPE:
                    continue
                if not m.isreg() or m.name.startswith("/") or ".." in parts:
                    raise UpdateError("the download holds something unexpected")
                total, count = total + m.size, count + 1
                if total > MAX_UNPACKED or count > MAX_FILES:
                    raise UpdateError("the download is larger than it should be")
                path = target.joinpath(*parts)
                path.parent.mkdir(parents=True, exist_ok=True)
                src = tar.extractfile(m)
                with open(path, "xb") as fh:
                    shutil.copyfileobj(src, fh)
                path.chmod(0o755 if m.mode & 0o100 else 0o644)
    except (tarfile.TarError, EOFError, OSError, zlib.error) as exc:
        raise UpdateError(f"the download can't be unpacked: {display(str(exc), 120)}") from exc


class Updater:
    def __init__(self, install_dir: Path, state_dir: Path, run_dir: Path = Path("/run/audio-player"),
                 get: Callable[..., bytes] = fetch, run=subprocess.run,
                 playing: Callable[[], bool] = lambda: False) -> None:
        self.install_dir, self.dir, self.run_dir = install_dir, state_dir / "update", run_dir
        self._get, self._run, self._playing = get, run, playing
        self.installed = read_version(install_dir)  # what runs, not what lies on the card
        self._lock = threading.Lock()
        self._found: dict | None = None
        self._phase = ""
        self._error = ""

    # ---- for the UI ----

    def status(self) -> dict:
        last = None
        try:
            last = json.loads((self.dir / "last.json").read_text())
        except (OSError, ValueError):
            pass
        phase = self._phase
        if not phase and (self.dir / "pending.json").exists():
            try:
                phase = (self.run_dir / "update.phase").read_text().strip()[:40]
            except OSError:
                phase = ""
            phase = phase or "installing"
        found = self._found
        return {
            "installed": self.installed, "phase": phase or None, "error": self._error or None, "last": last,
            "latest": found and {k: found[k] for k in ("version", "sha", "newer", "news", "checked_at")},
        }

    def check(self, force: bool = False) -> dict:
        if self.status()["phase"]:
            raise UpdateError("an update is running")
        with self._lock:
            old = self._found
            if force or not old or time.time() - old["checked_at"] > KEEP_CHECK_S:
                sha = self._get(f"https://api.github.com/repos/{REPO}/commits/main", 200,
                                "application/vnd.github.sha").decode("ascii", "replace").strip()
                if not SHA_RE.fullmatch(sha):
                    raise UpdateError("GitHub gave an unexpected answer")
                raw = f"https://raw.githubusercontent.com/{REPO}/{sha}"
                version = self._get(f"{raw}/VERSION", 100).decode("ascii", "replace").strip()
                if not as_tuple(version):
                    raise UpdateError("the version on GitHub can't be read")
                newer = as_tuple(version) > as_tuple(self.installed)
                notes = self._get(f"{raw}/CHANGELOG.md", 500_000).decode("utf-8", "replace") if newer else ""
                self._found = {"version": version, "sha": sha, "newer": newer, "news": news(notes, self.installed),
                               "checked_at": int(time.time())}
        return self.status()

    def start(self, sha: str) -> None:
        """Downloads and installs the version last found, if it is still this one."""
        found = self._found
        if not found or not found["newer"] or found["sha"] != sha:
            raise UpdateError("check for updates again")
        if not self._lock.acquire(blocking=False):
            raise UpdateError("an update is already on its way")
        try:
            if (self.dir / "pending.json").exists():
                raise UpdateError("an update is already on its way")
            self._error, self._phase = "", "downloading"
            threading.Thread(target=self._work, args=(found,), daemon=True, name="update").start()
        except BaseException:
            self._lock.release()
            raise

    def _work(self, found: dict) -> None:
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            if shutil.disk_usage(self.dir).free < NEEDED_MB * 1024 * 1024:
                raise UpdateError(f"the card needs {NEEDED_MB} MB free for an update")
            archive = self.dir / "new.tar.gz"
            archive.write_bytes(self._get(f"https://codeload.github.com/{REPO}/tar.gz/{found['sha']}", MAX_ARCHIVE))
            self.stage(archive, found["version"])
        except Exception as exc:  # noqa: BLE001 - whatever it was, it is said
            self._error = display(str(exc), 300) or type(exc).__name__
            # Not handed over after all: it would read "installing" for good.
            (self.dir / "pending.json").unlink(missing_ok=True)
            shutil.rmtree(self.dir / "new", ignore_errors=True)
        finally:
            (self.dir / "new.tar.gz").unlink(missing_ok=True)
            self._phase = ""
            self._lock.release()

    def stage(self, archive: Path, version: str) -> None:
        """Unpacks, checks, keeps the running version, and hands over to the unit."""
        new, old = self.dir / "new", self.dir / "previous"
        shutil.rmtree(new, ignore_errors=True)
        unpack(archive, new)
        if read_version(new) != version or any(not (new / f).is_file() for f in MUST_HAVE):
            raise UpdateError("the download is not complete")
        for script in ("install.sh", "scripts/self_update.sh"):
            if self._run(["bash", "-n", str(new / script)], capture_output=True, timeout=30, check=False).returncode:
                raise UpdateError(f"the new version is damaged ({script})")
        self._run(["rsync", "-a", "--delete", "--no-specials", f"{self.install_dir}/", f"{old}/"], capture_output=True, timeout=120, check=True)
        for f in ("tries", "going-back"):
            (self.dir / f).unlink(missing_ok=True)
        os.sync()  # all of it is on the card before anything says so
        tmp = self.dir / "pending.part"
        # The player only has to run afterwards if it did before.
        mpv = self._run(["systemctl", "is-active", "--quiet", "audio-player-mpv.service"], timeout=15, check=False)
        tmp.write_text(json.dumps({"version": version, "from": self.installed, "mpv": mpv.returncode == 0,
                                   "playing": bool(self._playing())}))
        tmp.replace(self.dir / "pending.json")
        os.sync()
        self._run([
            "install", "-m", "644", str(new / "systemd" / UNIT), f"/etc/systemd/system/{UNIT}"], timeout=15, check=True)
        self._run(["systemctl", "daemon-reload"], timeout=60, check=True)
        # Enabled: after a power cut on the way it goes on at the next start.
        self._run(["systemctl", "enable", "--quiet", UNIT], timeout=60, check=True)
        self._run(["systemctl", "start", "--no-block", UNIT], timeout=60, check=True)
