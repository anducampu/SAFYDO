"""The DABBoard setup dialog's backend: fetch, show the licence, install, enable.

SAFYDO ships nothing of the vendor's. The board itself downloads uGreen's bundle
from uGreen's URL, only when the user asks; scripts/radio_setup.sh checks it
against the pinned SHA-256 and prints the licence from inside it. Nothing is
installed until the user accepts that text; then the same zip is installed, the
acceptance time stored, and the radio option switched on (a reboot applies it).

Two slow steps (an 11 MB download, then WiringPi and the install), so each runs
on a thread and the UI polls `status()`.
"""

from __future__ import annotations

import subprocess
import threading
import time
from pathlib import Path
from typing import Any

from backend.textsafe import display

# Root-only state dir, never /var/tmp: a world-writable parent would let another
# local user own the stage and swap the zip between the checksum and the unzip.
STAGE = Path("/var/lib/audio-player/radio-setup")
ZIP = STAGE / "bundle.zip"
LICENCE_BEGIN = "--- vendor licence ---"
LICENCE_END = "----------------------"


class RadioSetup:
    def __init__(self, install_dir: Path, radio, cfg_set) -> None:
        self.script = install_dir / "scripts" / "radio_setup.sh"
        self.radio = radio
        self._cfg_set = cfg_set
        self._lock = threading.Lock()
        # idle | fetching | licence | installing | done | error
        self.phase = "idle"
        self.licence = ""
        self.error = ""

    def status(self) -> dict[str, Any]:
        return {
            "phase": self.phase,
            "licence": self.licence,
            "error": self.error,
            "tools_present": self.radio._tools_present(),
            "fitted": self.radio.fitted,
            "state": self.radio.state(),
        }

    def _run(self, *args: str, timeout: int) -> subprocess.CompletedProcess:
        return subprocess.run(
            [str(self.script), *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )

    @staticmethod
    def _why(proc: subprocess.CompletedProcess, fallback: str) -> str:
        lines = [ln for ln in (proc.stderr or "").splitlines() if ln.strip()]
        return display(lines[-1] if lines else fallback, 300)

    # --- step 1: fetch and show the licence ---------------------------------

    def fetch(self) -> None:
        with self._lock:
            if self.phase in ("fetching", "installing"):
                return
            self.phase, self.licence, self.error = "fetching", "", ""
        threading.Thread(target=self._fetch, daemon=True, name="radio-setup-fetch").start()

    def _fetch(self) -> None:
        try:
            self._prepare_stage()
            proc = self._run("--download-to", str(ZIP), "--licence-only", timeout=360)
            if proc.returncode != 0:
                raise RuntimeError(self._why(proc, "download failed"))
            out = proc.stdout or ""
            if LICENCE_BEGIN not in out:
                raise RuntimeError("the bundle has no licence text")
            text = out.split(LICENCE_BEGIN, 1)[1].split(LICENCE_END, 1)[0].strip()
            # display() per line: vendor text, so tidied, but its line breaks kept.
            self.licence = "\n".join(display(ln, 400) for ln in text.splitlines())[:8000]
            self.phase = "licence"
        except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
            self.error, self.phase = str(exc), "error"

    # --- step 2: accepted → install and switch on ---------------------------

    def install(self) -> None:
        with self._lock:
            if self.phase != "licence" or not ZIP.is_file():
                raise ValueError("Show the licence first")
            self.phase, self.error = "installing", ""
        threading.Thread(target=self._install, daemon=True, name="radio-setup-install").start()

    def _install(self) -> None:
        try:
            proc = self._run("--accept-licence", "--zip", str(ZIP), timeout=600)
            if proc.returncode != 0:
                raise RuntimeError(self._why(proc, "install failed"))
            self._cfg_set("radio.licence_accepted_at", time.strftime("%Y-%m-%dT%H:%M:%S%z"))
            if not self.radio.enabled():
                self.radio.set_enabled(True)  # config.txt block; applies at reboot
            self.phase = "done"
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            self.error, self.phase = str(exc), "error"
        finally:
            self._discard_zip()

    def cancel(self) -> None:
        with self._lock:
            if self.phase in ("fetching", "installing"):
                return  # let it finish; the zip is removed afterwards or on the next cancel
            self.phase, self.licence, self.error = "idle", "", ""
            self._discard_zip()

    @staticmethod
    def _prepare_stage() -> None:
        """A real directory owned by root, mode 0700; anything else is refused."""
        import os
        import stat

        try:
            STAGE.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = os.lstat(STAGE)
        except OSError as exc:
            raise RuntimeError(f"cannot create {STAGE}: {exc}") from exc
        if not stat.S_ISDIR(st.st_mode) or st.st_uid != 0:
            raise RuntimeError(f"{STAGE} is not a root-owned directory; remove it and try again")
        os.chmod(STAGE, 0o700)

    @staticmethod
    def _discard_zip() -> None:
        try:
            ZIP.unlink()
        except OSError:
            pass
