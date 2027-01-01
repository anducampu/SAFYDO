"""Warns before the board struggles: CPU, temperature, RAM, room on the main drive.

A thread reads four small numbers every 5 s (/proc, /sys, statvfs; no process is
started) and holds each against a limit. What is busy is averaged first, so a
station change or a page load is no alarm, and a warning ends only well under
its limit, so it doesn't flicker. status() goes to the web page's header and to
MQTT. What uses the most is measured by usage.py, only when somebody looks.
"""

from __future__ import annotations

import shutil
import threading
import time
from collections import deque
from typing import Any, Callable

from backend.services.resources import _cpu_times, _meminfo, _read_int

GB = 1024 ** 3
EVERY_S = 5.0
START_GRACE_S = 120  # starting up is busy, and nothing to act on

# limit: the default of the yellow warning, which can be set. critical: the red
# one, fixed, where trouble really starts. back: how far under the limit it ends.
CHECKS: dict[str, dict[str, Any]] = {
    # Sound needs time left on every core; over 90 % it starts to drop out.
    "cpu": {"key": "cpu_percent", "limit": 75, "critical": 90, "back": 8, "window": 60, "range": (40, 89), "unit": "%"},
    # The Pi's firmware slows the processor down from 80 °C.
    "temperature": {"key": "temperature_c", "limit": 70, "critical": 80, "back": 4, "window": 30, "range": (50, 79), "unit": "°C"},
    # Of 512 MB, 8 % is under 40 MB: the next big page or stream may not fit.
    "ram": {"key": "ram_percent", "limit": 85, "critical": 92, "back": 4, "window": 30, "range": (50, 91), "unit": "%"},
    # Free room, not a share: 10 % of a large SSD is plenty. Recording stops at 0.1-0.2 GB.
    "disk": {"key": "disk_free_gb", "limit": 2.0, "critical": 0.5, "back": 0.2, "window": 0, "range": (0.6, 50.0), "unit": "GB"},
}
NAMES = {"cpu": "Processor", "temperature": "Temperature", "ram": "Memory", "disk": "Main drive"}


def validate(patch: dict) -> dict:
    out: dict[str, Any] = {}
    by_key = {c["key"]: c for c in CHECKS.values()}
    for key, value in patch.items():
        if key == "enabled":
            if not isinstance(value, bool):
                raise ValueError("enabled: true or false")
            out[key] = value
            continue
        if key not in by_key:
            raise ValueError(f"unknown setting: {key}")
        low, high = by_key[key]["range"]
        try:
            number = float(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"{key}: not a number") from exc
        if isinstance(value, bool) or not low <= number <= high:
            raise ValueError(f"{key}: {low} to {high}")
        out[key] = round(number, 1) if key == "disk_free_gb" else int(number)
    return out


def _text(which: str, level: str, value: float) -> str:
    red = level == "critical"
    if which == "cpu":
        return f"The processor has been {value:.0f} % busy for the last minute. " + (
            "The sound may drop out." if red else "There is little left for more features.")
    if which == "temperature":
        return f"The processor is at {value:.0f} °C. " + (
            "The Pi slows itself down to cool off." if red else "At 80 °C the Pi slows itself down.")
    if which == "ram":
        return f"{value:.0f} % of the memory is in use. " + (
            "Something may be stopped to make room." if red else "Pages and streams may get slow.")
    return f"{value:.1f} GB left on the main drive. " + (
        "Recordings stop and updates fail." if red else "Recordings and updates need room.")


class Health:
    def __init__(self, cfg_get: Callable[[str], Any], cfg_set: Callable[[str, str], None], root: str = "/",
                 now: Callable[[], float] = time.monotonic) -> None:
        self._cfg_get, self._cfg_set, self._root, self._now = cfg_get, cfg_set, root, now
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._begun = now()
        self._seen: dict[str, deque] = {k: deque() for k in CHECKS}
        self._levels: dict[str, dict] = {}
        self._cpu: tuple[int, int] | None = None

    # ---- settings ----

    def settings(self) -> dict:
        out: dict[str, Any] = {"enabled": str(self._cfg_get("health.enabled")).lower() not in ("false", "0", "no")}
        for c in CHECKS.values():
            try:
                out.update(validate({c["key"]: self._cfg_get(f"health.{c['key']}")}))
            except ValueError:
                out[c["key"]] = c["limit"]
        return out

    def update(self, patch: dict) -> dict:
        for key, value in validate(patch).items():
            self._cfg_set(f"health.{key}", str(value).lower() if isinstance(value, bool) else str(value))
        self._judge()
        return self.settings()

    # ---- the watch ----

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._run, name="health", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self.tick(self._read())
            except Exception as exc:  # noqa: BLE001 — the watch goes on
                print(f"health: {type(exc).__name__}: {exc}", flush=True)
            self._stop.wait(EVERY_S)

    def _read(self) -> dict[str, float]:
        out: dict[str, float] = {}
        try:
            idle, total = _cpu_times()
            if self._cpu and total > self._cpu[1]:
                out["cpu"] = 100.0 * (1 - (idle - self._cpu[0]) / (total - self._cpu[1]))
            self._cpu = (idle, total)
        except (OSError, ValueError, IndexError):
            pass
        temp = _read_int("/sys/class/thermal/thermal_zone0/temp")
        if temp is not None:
            out["temperature"] = temp / 1000
        mem = _meminfo()
        if mem.get("MemTotal") and "MemAvailable" in mem:
            out["ram"] = 100.0 * (1 - mem["MemAvailable"] / mem["MemTotal"])
        try:
            out["disk"] = shutil.disk_usage(self._root).free / GB
        except OSError:
            pass
        return out

    def tick(self, values: dict[str, float]) -> None:
        now = self._now()
        with self._lock:
            for which, value in values.items():
                seen = self._seen[which]
                seen.append((now, value))
                while seen[0][0] < now - CHECKS[which]["window"]:
                    seen.popleft()
        self._judge()

    def _mean(self, which: str) -> float | None:
        """Over the window; None until there is one."""
        seen, window = self._seen[which], CHECKS[which]["window"]
        if not seen or seen[-1][0] - seen[0][0] < window - 1.5 * EVERY_S:
            return None
        return sum(v for _, v in seen) / len(seen)

    def _judge(self) -> None:
        s, now = self.settings(), self._now()
        with self._lock:
            for which, c in CHECKS.items():
                value = self._mean(which)
                if value is None or (which == "cpu" and now - self._begun < START_GRACE_S):
                    continue
                sign = -1 if which == "disk" else 1  # little room is the bad side there
                old = (self._levels.get(which) or {}).get("level")

                def over(limit: float, held: bool) -> bool:
                    return sign * value >= sign * limit - (c["back"] if held else 0)  # noqa: B023

                level = ("critical" if over(c["critical"], old == "critical")
                         else "warning" if over(s[c["key"]], old is not None) else None)
                if not level:
                    self._levels.pop(which, None)
                    continue
                since = self._levels[which]["since"] if old else int(time.time())
                self._levels[which] = {"level": level, "value": round(value, 1), "limit": s[c["key"]], "since": since}

    def alerts(self) -> list[dict]:
        if not self.settings()["enabled"]:
            return []
        with self._lock:
            return [{"id": which, "name": NAMES[which], "unit": CHECKS[which]["unit"], **a, "text": _text(which, a["level"], a["value"])}
                    for which, a in ((w, dict(self._levels[w])) for w in CHECKS if w in self._levels)]

    def describe(self) -> dict:
        with self._lock:
            values = {w: self._seen[w][-1][1] if self._seen[w] else None for w in CHECKS}
        return {
            "settings": self.settings(),
            "limits": {c["key"]: {"default": c["limit"], "critical": c["critical"], "min": c["range"][0], "max": c["range"][1],
                                  "unit": c["unit"]} for c in CHECKS.values()},
            "values": {w: round(v, 1) if v is not None else None for w, v in values.items()},
            "alerts": self.alerts(),
        }
