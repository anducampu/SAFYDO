"""Keeps the station lists of two SAFYDO boxes the same, both ways.

One box does the work (the one that can reach the other: they may sit on
different networks, with only one direction open). It reads the other's list,
merges the two and writes the result to both.

The merge is three-way. `base` is the list both boxes had after the last sync,
so a station missing on one side is known to be deleted there (it was in the
base) or new on the other (it was not). Without a base (first sync, a new card
in the other box) nothing is ever deleted: the result is everything from both.

Per box, never synced: codec/bitrate/sample rate (each box measures its own;
only gaps are filled) and, unless asked for, favorites.
"""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from backend.services import station_lookup, stream_info
from backend.textsafe import display

VERSION = 1  # of the exchanged format: a field one box doesn't know would read as "removed there"
EVERY = 20.0  # one small request; nothing is written while nothing changed
EVERY_OFFLINE = 60.0
TIMEOUT = 10
LOGO_TIMEOUT = 110  # 3 MB over a slow WiFi dongle (35 KB/s measured); nginx gives up at 120
LOGOS_PER_PASS = 180  # seconds; the rest next pass, so the lists stay in step meanwhile
MAX_LIST_BYTES = 4 * 1024 * 1024
MAX_STATIONS = 5000
CONTENT = ("name", "url", "genre", "category", "homepage", "color", "logo", "eink", "eink_logo", "disabled")
HOST_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9.-]{0,250}[A-Za-z0-9])?(?::\d{1,5})?$")


class SyncError(Exception):
    """A reason the user can read."""


# ---- Merge (pure) ------------------------------------------------------------


def _content(s: dict) -> dict:
    return {k: s[k] for k in CONTENT if s.get(k)}


def base_of(streams: list[dict], favorites: bool) -> list[dict]:
    """What is remembered of an agreed list. A favorite is left out when it
    isn't synced, so switching that on later starts from both boxes' hearts."""
    return [
        {"id": s["id"], **_content(s), **({"favorite": bool(s.get("favorite"))} if favorites else {})}
        for s in streams
    ]


def _pair_ids(local: list[dict], peer: list[dict], base: dict[str, dict]) -> list[dict]:
    """The peer's stations under this box's ids. The id is made from the name on
    each box, so the same station can have two ids and two stations one id."""
    by_id = {s["id"]: s for s in local}
    by_url = {s["url"]: s["id"] for s in reversed(local)}
    taken = set(by_id) | {s["id"] for s in peer} | set(base)
    # Peer rows that keep their id, and with which address.
    kept = {s["id"]: s["url"] for s in peer if (m := by_id.get(s["id"])) and (s["id"] in base or m["url"] == s["url"])}
    used: set[str] = set()
    out = []
    for s in peer:
        sid = s["id"]
        mine = by_id.get(sid)
        if mine is None or (sid not in base and mine["url"] != s["url"]):
            same = by_url.get(s["url"])
            # Not when that station moved to another address there: this is a new one.
            if same and kept.get(same, s["url"]) == s["url"]:
                sid = same
            elif mine is not None:  # same id, another station
                n = 2
                while f"{sid}-{n}" in taken:
                    n += 1
                sid = f"{sid}-{n}"
                taken.add(sid)
        if sid in used:
            continue  # in the peer's list twice
        used.add(sid)
        out.append({**s, "id": sid})
    return out


def renamed(before: list[dict], after: list[dict]) -> dict[str, str]:
    """{old id: new id} of stations whose id now is gone or means another one."""
    now, by_url = {s["id"]: s["url"] for s in after}, {s["url"]: s["id"] for s in reversed(after)}
    return {s["id"]: by_url[s["url"]] for s in before if s["url"] in by_url and now.get(s["id"]) != s["url"]}


def _merge_one(mine: dict, theirs: dict, old: dict | None, favorites: bool) -> dict:
    out = {"id": mine["id"]}
    for key in CONTENT:
        a, b = mine.get(key), theirs.get(key)
        if old is None:
            value = a or (b if key != "disabled" else None)
        else:
            value = b if a == old.get(key) else a  # changed on both: this box wins
        if value:
            out[key] = value
    if favorites:
        a, b = bool(mine.get("favorite")), bool(theirs.get("favorite"))
        if old is None or "favorite" not in old:
            out["favorite"] = a or b
        else:
            out["favorite"] = b if a == bool(old["favorite"]) else a
    return out


def _for_box(merged: dict, own: dict | None, other: dict | None, favorites: bool) -> dict:
    """The merged station as one box stores it: its own measurements first."""
    out = {k: v for k, v in merged.items() if k != "favorite"}
    out["favorite"] = bool(merged.get("favorite")) if favorites else bool(own and own.get("favorite"))
    sources = [s for s in (own, other) if s]
    for s in sources:
        if s.get("url") == out["url"] and s.get("codec"):
            out.update({k: s[k] for k in stream_info.FIELDS if s.get(k)})
            break
    added = next((s["added_at"] for s in sources if s.get("added_at")), None)
    if added:
        out["added_at"] = added
    return out


def _order(local: list[str], peer: list[str], base: list[str], kept: set[str]) -> list[str]:
    """One order for both: the one that was changed since the last sync (this
    box's when both or neither were), the other's own stations put in after the
    station they follow there."""
    local, peer = [i for i in local if i in kept], [i for i in peer if i in kept]
    in_local, in_peer, in_base = set(local), set(peer), set(base)
    common = in_local & in_peer & in_base
    seq = lambda ids: [i for i in ids if i in common]  # noqa: E731
    peer_moved = seq(peer) != seq(base) and seq(local) == seq(base)
    first, second = (peer, local) if peer_moved else (local, peer)
    out, have = list(first), set(first)
    before = None
    for i in second:
        if i not in have:
            out.insert(out.index(before) + 1 if before else 0, i)
            have.add(i)
        before = i
    return out


def merge(
    local: list[dict], peer: list[dict], base: list[dict] | None, favorites: bool, restore: bool = False
) -> dict:
    """{"local", "peer": the lists to store on each box, "removed_here",
    "removed_there": names the merge deletes from each box}. `restore` brings
    deleted stations back instead."""
    old = {s["id"]: s for s in base or []}
    peer = _pair_ids(local, peer, old)
    L, P = {s["id"]: s for s in local}, {s["id"]: s for s in peer}
    merged: dict[str, dict] = {}
    removed_here, removed_there, removed_ids = [], [], []
    for sid in [*L, *(i for i in P if i not in L)]:
        a, b, o = L.get(sid), P.get(sid), old.get(sid)
        if a and b:
            merged[sid] = _merge_one(a, b, o, favorites)
            continue
        one = a or b
        # Deleted on one box, untouched on the other: deleted. Edited there
        # meanwhile: kept, the edit says it is still wanted.
        if o is not None and not restore and _content(one) == _content(o):
            (removed_here if a else removed_there).append(one["name"])
            # With the side: the same station gone from the other box is another question.
            removed_ids.append(f"{'here' if a else 'there'}:{sid}")
            continue
        merged[sid] = {
            "id": sid,
            **_content(one),
            **({"favorite": bool(one.get("favorite"))} if favorites else {}),
        }
    order = _order([s["id"] for s in local], [s["id"] for s in peer], [s["id"] for s in base or []], set(merged))
    return {
        "local": [_for_box(merged[i], L.get(i), P.get(i), favorites) for i in order],
        "peer": [_for_box(merged[i], P.get(i), L.get(i), favorites) for i in order],
        "removed_here": removed_here,
        "removed_there": removed_there,
        "removed_ids": removed_ids,
    }


def too_many(count: int, known: int) -> bool:
    """A delete this large may be an accident (a wrong file restored): ask."""
    return count > max(5, known // 10)


# ---- This box's side of the exchange -----------------------------------------


def own_id() -> str:
    try:
        raw = Path("/etc/machine-id").read_text().strip()
    except OSError:
        raw = ""
    return hashlib.sha256(f"safydo-sync:{raw}".encode()).hexdigest()[:16]


def missing_logos(streams: list[dict]) -> list[str]:
    names = {str(s[k]) for s in streams for k in ("logo", "eink_logo") if s.get(k)}
    return sorted(n for n in names if not (station_lookup.LOGO_DIR / n).is_file())


def store_named_logo(name: str, data: bytes) -> bool:
    """Keeps a logo the other box sent, only if it is an image we would accept
    ourselves and is the content its name promises."""
    if not station_lookup.LOGO_NAME_RE.match(name):
        return False
    found = station_lookup.logo_from_bytes(data, allow_svg=name.endswith(".svg"), min_side=1)
    if not found:
        return False
    digest = hashlib.sha1(found["data"]).hexdigest()[:16]
    if f"{digest}.{found['ext']}" != name:
        return False
    station_lookup.store_logo(found)
    return True


def _opener() -> urllib.request.OpenerDirector:
    """Plain HTTP only. build_opener() adds HTTPS too, and loads every
    certificate of the system for it: most of what a check every 20 s cost."""
    opener = urllib.request.OpenerDirector()
    for handler in (urllib.request.HTTPHandler, urllib.request.HTTPDefaultErrorHandler, _NoRedirect,
                    urllib.request.HTTPErrorProcessor):
        opener.add_handler(handler())
    return opener


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class StationSync:
    def __init__(self, player, state_dir: Path, cfg_get, cfg_set, hostname, on_renamed=lambda ids: None) -> None:
        self.player = player
        self.state_file = state_dir / "station_sync.json"
        self._cfg_get, self._cfg_set, self._hostname = cfg_get, cfg_set, hostname
        self._on_renamed = on_renamed
        self._wake = threading.Event()
        self._stop = threading.Event()
        self._run_lock = threading.Lock()
        self._thread: threading.Thread | None = None
        self._seen: tuple | None = None  # (own rev, peer rev) of the last finished pass
        self._answer: tuple[bool, frozenset] | None = None  # the user's reply to a held delete, and to which
        self._held_ids: frozenset = frozenset()
        self._logo_errors: set[str] = set()
        self.logos_left = 0
        self.held: dict | None = None
        self.error: str | None = None
        self.peer: dict = {}
        self.last_ok = 0.0
        self.changed_at = 0  # when a sync last changed this box's list (the UI reloads on it)
        self.caller: dict = {}  # the box that keeps this one in step

    # Settings

    def settings(self) -> dict:
        on = lambda key: str(self._cfg_get(key) or "false").lower() in ("true", "1", "yes")  # noqa: E731
        return {
            "enabled": on("station_sync.enabled"),
            "host": str(self._cfg_get("station_sync.host") or "").strip(),
            "favorites": on("station_sync.favorites"),
        }

    def configure(self, enabled: bool | None, host: str | None, favorites: bool | None) -> dict:
        cur = self.settings()
        host = cur["host"] if host is None else re.sub(r"^https?://", "", host.strip(), flags=re.I).rstrip("/")
        if host and not HOST_RE.match(host):
            raise ValueError("Type the other box's address, like 192.168.2.50 or safydo-zero.local")
        enabled = cur["enabled"] if enabled is None else enabled
        if enabled and not host:
            raise ValueError("Type the other box's address first")
        if enabled and (not cur["enabled"] or host != cur["host"]):
            try:
                self._fetch(host)  # says at once when it can't work
            except SyncError as exc:
                raise ValueError(str(exc)) from exc
        with self._run_lock:
            self._cfg_set("station_sync.host", host)
            self._cfg_set("station_sync.enabled", "true" if enabled else "false")
            if favorites is not None:
                self._cfg_set("station_sync.favorites", "true" if favorites else "false")
            self._seen = self.held = self.error = self._answer = None
        self._wake.set()
        return self.status()

    def resolve(self, remove: bool, token: str) -> None:
        """The answer covers the stations that were shown, and only those: the
        token names them, so a page left open can't approve a later delete."""
        with self._run_lock:
            if not self.held or token != self.held["token"]:
                raise ValueError("The deleted stations changed meanwhile. Look at the list again")
            self._answer = (remove, self._held_ids)
        self._wake.set()

    def status(self) -> dict:
        s = self.settings()
        caller = self.caller if self.caller and time.time() - self.caller["at"] < 600 else None
        return {
            **s,
            "peer": self.peer.get("name") if s["enabled"] else None,
            "last_ok": int(self.last_ok) or None,
            "error": self.error if s["enabled"] else None,
            "held": self.held if s["enabled"] else None,
            "logos_left": self.logos_left if s["enabled"] else 0,
            "caller": caller["name"] if caller else None,
        }

    # What the other box asks of this one

    def payload(self, known_rev: str = "", caller: str = "") -> dict:
        if caller:
            self.caller = {"name": display(caller, 64), "at": time.time()}
        rev, streams = self.player.streams_snapshot()
        out = {
            "version": VERSION,
            "id": own_id(),
            "name": self._hostname(),
            "rev": rev,
            "active": self.settings()["enabled"],
            "missing_logos": missing_logos(streams),
        }
        if rev != known_rev:
            out["streams"] = streams
        return out

    def accept(self, streams: list, rev: str) -> dict | None:
        """The merged list from the other box; None if this one changed meanwhile."""
        _, before = self.player.streams_snapshot()
        new = self._checked(streams)
        if not self.player.sync_streams(new, rev):
            return None
        if ids := renamed(before, new):
            try:
                self._on_renamed(ids)
            except OSError as exc:
                print(f"station sync: alarms and recordings: {exc}", flush=True)
        self.changed_at = int(time.time())
        return self.payload()

    def _checked(self, streams) -> list[dict]:
        """A list from the network, as this box would store it. One bad row
        refuses the lot: a dropped row would look like a deleted station."""
        if not isinstance(streams, list) or len(streams) > MAX_STATIONS:
            raise ValueError("not a station list")
        out, ids = [], set()
        for s in streams:
            sid = s.get("id") if isinstance(s, dict) else None
            if not isinstance(sid, str) or not sid or len(sid) > 200 or sid in ids:
                raise ValueError("a station without its own id")
            ids.add(sid)
            out.append({"id": sid, **self.player.clean_stream(s)})
        return out

    # HTTP

    def _request(self, host: str, path: str, data: bytes | None = None, ctype: str = "application/json",
                 limit: int = MAX_LIST_BYTES, timeout: float = TIMEOUT) -> bytes:
        url = f"http://{host}{path}"
        if not station_lookup.host_is_lan(url):
            raise SyncError(f"{host} was not found on the home network")
        if not station_lookup.host_allowed(url, False):
            raise SyncError("That is this box's own address")
        opener = _opener()
        req = urllib.request.Request(url, data=data, method="GET" if data is None else "PUT")
        if data is not None:
            req.add_header("Content-Type", ctype)
        try:
            with opener.open(req, timeout=timeout) as r:
                # The timeout above is per read: a server that trickles could hold
                # the worker for ever, so the whole answer has a deadline too.
                deadline, body = time.monotonic() + timeout, b""
                while len(body) <= limit:
                    chunk = r.read1(65536)
                    if not chunk:
                        break
                    body += chunk
                    if time.monotonic() > deadline:
                        raise TimeoutError("too slow")
        except urllib.error.HTTPError as exc:
            exc.close()
            if exc.code == 409:
                raise
            if exc.code in (401, 307):  # 307: login and HTTPS on, it wants a browser on HTTPS
                raise SyncError("The other box asks for a login. Switch its web login off to sync") from exc
            if exc.code in (404, 405):
                raise SyncError("The other box has no station sync yet. Update it") from exc
            raise SyncError(f"The other box answered with an error ({exc.code})") from exc
        except (OSError, ValueError) as exc:
            raise SyncError(f"{host} doesn't answer") from exc
        if len(body) > limit:
            raise SyncError("The other box sent too much")
        return body

    def _reply(self, body: bytes) -> dict:
        try:
            got = json.loads(body)
            if not isinstance(got, dict) or not isinstance(got.get("rev"), str):
                raise ValueError("not a sync answer")
            if got.get("version") != VERSION:
                raise SyncError("The two boxes run different versions. Update both")
            if "streams" in got:
                got["streams"] = self._checked(got["streams"])
        except ValueError as exc:
            raise SyncError("That address didn't answer like a SAFYDO box") from exc
        got["name"] = display(got.get("name"), 64)
        got["id"] = str(got.get("id"))[:64]
        names = got.get("missing_logos")
        got["missing_logos"] = [
            n for n in (names if isinstance(names, list) else [])
            if isinstance(n, str) and station_lookup.LOGO_NAME_RE.match(n)
        ]
        return got

    def _fetch(self, host: str, known_rev: str = "") -> dict:
        query = urllib.parse.urlencode({"rev": known_rev, "caller": self._hostname()})
        got = self._reply(self._request(host, f"/api/stations/sync/list?{query}"))
        if got.get("active"):
            raise SyncError("The other box already syncs with one. Switch it off there or here")
        return got

    # The pass

    def _load(self) -> dict:
        try:
            got = json.loads(self.state_file.read_text())
            return got if isinstance(got, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, state: dict) -> None:
        tmp = self.state_file.with_suffix(".part")
        tmp.write_text(json.dumps(state, ensure_ascii=False))
        tmp.replace(self.state_file)

    def run_once(self) -> None:
        with self._run_lock:
            s = self.settings()
            missing = self._pass(s["host"], s["favorites"]) if s["enabled"] else None
        # Outside the lock: a big logo over slow WiFi takes a minute, and the
        # switch in Settings must not wait for it.
        if missing is not None:
            self._logos(s["host"], missing)

    def _pass(self, host: str, favorites: bool) -> list[str] | None:
        """The logos the other box still lacks; None when the pass didn't finish."""
        rev, mine = self.player.streams_snapshot()
        settled = self._seen and self._seen[0] == rev and not self._answer
        got = self._fetch(host, self._seen[1] if settled else "")
        self.peer = {"name": got["name"], "id": got["id"]}
        if "streams" in got:
            got = self._merge(host, favorites, rev, mine, got)
            if got is None:
                return None
        self.last_ok = time.time()
        return got["missing_logos"]

    def _merge(self, host: str, favorites: bool, rev: str, mine: list[dict], got: dict) -> dict | None:
        state = self._load()
        base = state.get("base") if state.get("peer") == got["id"] else None
        theirs = got["streams"]
        mine = self._checked(mine)  # a hand-edited file compares like the other box's list
        if not mine or not theirs:
            base = None  # an empty list is a fresh or broken box, not a wish
        answer, self._answer = self._answer, None
        res = merge(mine, theirs, base, favorites, restore=bool(answer) and not answer[0])
        ids = frozenset(res["removed_ids"])
        approved = answer is not None and ids <= answer[1]
        gone = max(len(res["removed_here"]), len(res["removed_there"]))
        if not approved and too_many(gone, len(base or [])):
            here = len(res["removed_here"]) >= len(res["removed_there"])
            names = res["removed_here"] if here else res["removed_there"]
            self._held_ids = ids
            self.held = {
                "deleted_on": got["name"] if here else self._hostname(),
                "count": len(names),
                "names": names[:8],
                "token": hashlib.sha256("\n".join(sorted(ids)).encode()).hexdigest()[:16],
            }
            return None  # nothing is synced until the user answers
        self.held = None
        # The other box first. If this one can't be written after it, the next
        # pass finds the same changes on both and settles.
        if res["peer"] != theirs:
            body = json.dumps({"rev": got["rev"], "streams": res["peer"]}, ensure_ascii=False).encode()
            try:
                got = self._reply(self._request(host, "/api/stations/sync/list", body))
            except urllib.error.HTTPError:
                self._wake.set()
                return None  # edited there this very moment: again, from its new list
        if res["local"] != mine:
            if not self.player.sync_streams(res["local"], rev):
                self._wake.set()
                return None
            self.changed_at = int(time.time())
            rev, _ = self.player.streams_snapshot()
        new = {"peer": got["id"], "base": base_of(res["local"], favorites)}
        if new != state:
            self._save(new)
        self._seen = (rev, got["rev"])
        return got

    def _logos(self, host: str, theirs_missing: list[str]) -> None:
        """Pictures travel after the lists: a list write removes every logo no
        station points at. One that can't be had is asked for again next pass."""
        limit = station_lookup.MAX_IMAGE_BYTES
        _, mine = self.player.streams_snapshot()
        got_one, sent = False, set()
        deadline = time.monotonic() + LOGOS_PER_PASS

        def go_on() -> bool:
            s = self.settings()
            return s["enabled"] and s["host"] == host and time.monotonic() < deadline and not self._stop.is_set()

        for name in missing_logos(mine):
            if name in theirs_missing:
                continue
            if not go_on():
                break
            try:
                got_one |= store_named_logo(name, self._request(host, f"/api/logos/{name}", limit=limit, timeout=LOGO_TIMEOUT))
            except SyncError as exc:
                self._logo_failed(name, exc)
        if got_one:
            self.changed_at = int(time.time())
        for name in theirs_missing:
            path = station_lookup.LOGO_DIR / name
            if not path.is_file():
                continue
            if not go_on():
                break
            try:
                self._request(host, f"/api/stations/sync/logo/{name}", path.read_bytes(),
                              "application/octet-stream", timeout=LOGO_TIMEOUT)
                sent.add(name)
            except SyncError as exc:
                self._logo_failed(name, exc)
        self.logos_left = len(set(missing_logos(mine)) | (set(theirs_missing) - sent))

    def _logo_failed(self, name: str, exc: Exception) -> None:
        if name not in self._logo_errors:  # once each, not every pass
            self._logo_errors.add(name)
            print(f"station sync: logo {name}: {exc}", flush=True)

    # Worker

    def start(self) -> None:
        self._thread = threading.Thread(target=self._loop, daemon=True, name="station-sync")
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self._wake.set()

    def _loop(self) -> None:
        self._stop.wait(15)  # after a boot: network and playback first
        while not self._stop.is_set():
            self._wake.clear()
            wait = EVERY
            if self.settings()["enabled"]:
                try:
                    self.run_once()
                    self.error = None
                except Exception as exc:  # noqa: BLE001 — a sync must never end the worker
                    text = str(exc) if isinstance(exc, SyncError) else f"Sync failed: {type(exc).__name__}: {exc}"
                    if text != self.error:
                        print(f"station sync: {text}", flush=True)
                    self.error, wait = text, EVERY_OFFLINE
            self._stop.wait(1)
            self._wake.wait(wait)
