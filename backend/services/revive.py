"""Starts a source again that nobody stopped.

mpv reconnects a station by itself for a few seconds only. A router that starts
again takes minutes, and after a power cut the box is up before the internet is.
mpv is then idle, or "paused at the end" (--keep-open), and would stay so.

Two cases, both only until the user stops or chooses something:
- a live source that played and was cut off;
- anything that played when mpv itself ended (a crash);
- whatever was to be resumed after a start (expect()) and has not played yet.
A source the user picked that never played is not tried again: the page said so.
"""

from __future__ import annotations

import threading
import time
from typing import Callable

from backend.services.mpv import MpvError

TICK_S = 3
WAITS_S = (6, 10, 20, 40, 60)  # before each try; the last one goes on
STEADY_S = 30  # played this long: the next cut is a new one
GIVE_UP = 10  # tries with nothing to play (its file is gone)


class Revive:
    def __init__(self, player, ready: Callable[[], bool], busy: Callable[[], bool]) -> None:
        self.player, self.ready, self.busy = player, ready, busy
        # Loads are told apart by mpv.loaded_at; 0 is one from before this
        # backend started, which mpv outlives.
        self._played: float | None = None  # the one that made sound
        self._expected: float | None = None  # one this box started by itself
        self._pid: object = None  # mpv's, while it played
        self._live = False
        self._gone_at: float | None = None
        self._since: float | None = None  # moving since
        self._pos: float | None = None
        self._tries = self._empty = 0
        self._thread: threading.Thread | None = None

    def expect(self) -> None:
        """What was just started should play, however long it takes."""
        self._expected = self.player.mpv.loaded_at

    def tick(self) -> None:
        p, now = self.player, time.monotonic()
        mpv, load = p.mpv, p.mpv.loaded_at
        if not mpv.available() or (p.stopped_at and p.stopped_at >= load) or self.busy():
            self._gone_at = self._since = None
            return
        cut = p.cut_off()
        if not cut and not mpv.get_property_safe("idle-active", True):
            pos = mpv.get_property_safe("time-pos")
            if isinstance(pos, (int, float)) and pos != self._pos:
                pid = mpv.get_property_safe("pid")
                if self._pos is not None and (self._played != load or self._pid != pid):
                    self._played, self._live, self._pid = load, p.is_radio(), pid
                    self._expected = None  # it came: from here on it counts as played
                self._pos = pos
                self._since = self._since or now
                if now - self._since > STEADY_S:
                    self._tries = self._empty = 0
            else:
                self._since = None
                if mpv.get_property_safe("pause", False):
                    self._played = None  # the user's pause: a new mpv stays quiet too
            self._gone_at = None
            return
        self._since = self._pos = None
        if self._played == load:
            wanted = self._live or self._pid != mpv.get_property_safe("pid")
        else:
            wanted = self._expected == load
        if not wanted:
            return
        if self._gone_at is None:
            self._gone_at = now
        if now - self._gone_at < WAITS_S[min(self._tries, len(WAITS_S) - 1)] or not self.ready():
            return
        if self._empty >= GIVE_UP:
            return
        self._tries += 1
        self._gone_at = None
        print(f"revive: the source is gone, starting it again (try {self._tries})", flush=True)
        try:
            self._empty = 0 if p.resume_last() else self._empty + 1
        finally:
            # Also after a failure: the load itself happened. Not if the user
            # chose something in the meantime.
            if p.picked_at < now:
                self.expect()

    def start(self) -> None:
        if self._thread is not None:
            return

        def loop() -> None:
            while True:
                time.sleep(TICK_S)
                try:
                    self.tick()
                except (MpvError, OSError, ValueError):
                    pass  # still no connection, or mpv is busy: the next try
                except Exception as exc:  # noqa: BLE001 - keep watching
                    print(f"revive: {type(exc).__name__}: {exc}", flush=True)

        self._thread = threading.Thread(target=loop, daemon=True, name="revive")
        self._thread.start()
