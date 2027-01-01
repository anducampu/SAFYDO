"""MQTT control: SAFYDO as an IoT device (off until switched on in Settings).

Every command goes through the backend's own HTTP API on 127.0.0.1:8000, so
MQTT gets exactly the checks, locks and side effects the web UI gets. Nothing
here touches the player directly, except the few actions that have no endpoint
(station stepping), which main.py hands in as `local_fn`.

Topics, under `base_topic` (default safydo/<hostname>):
  <base>/availability   retained online|offline (offline is also the last will)
  <base>/info           retained: hostname, client id, commands this box accepts
  <base>/status         full state in the chosen format (json|text|csv)
  <base>/state/<field>  one plain value per field, retained (state, volume, ...)
  <base>/cmd            command + arguments in the payload, any of the 3 formats
  <base>/cmd/<name>     the payload is the argument ("40" on cmd/volume)
  <base>/result         one reply per command: {cmd, ok, detail, id}
  <base>/data/<what>    answer to a `get` (station list, devices, ...)

Retained messages on the command topics are ignored, so a command left on the
broker by mistake is never replayed at every reconnect (same rule as the hub
bridges). Settings live in /var/lib/audio-player/mqtt/ (0600, root): the
password and the TLS files never reach player.yaml, the API or the UI.

paho-mqtt 1.6 (Bookworm) and 2.x (Trixie) are both handled.
"""

from __future__ import annotations

import csv
import io
import json
import os
import queue
import re
import socket
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any, Callable

from backend.textsafe import display

API = "http://127.0.0.1:8000"
MAX_PAYLOAD = 64 * 1024

GROUPS: dict[str, tuple[str, bool]] = {
    # id: (what it covers, default)
    "playback": ("Play, pause, stop, next/previous, seek, live", True),
    "sources": ("Play a station, link, playlist, file or recording; USB rescan", True),
    "volume": ("Volume, mute, follow the speaker's volume", True),
    "sound": ("Equalizer, outputs, Codec Zero, line in / mic", True),
    "radio": ("FM/DAB tuner and the FM transmitter", True),
    "bluetooth": ("Bluetooth on/off, connect, codec, main speaker", True),
    "recording": ("Start and stop recording", True),
    "query": ("get: read lists and settings (read-only)", True),
    "system": ("Reboot and shut down", False),
    "api": ("api: any backend endpoint (expert, full control)", False),
}

DEFAULTS: dict[str, Any] = {
    "enabled": False,
    "host": "",
    "port": 1883,
    "transport": "tcp",  # tcp | websockets
    "ws_path": "/mqtt",
    "security": "none",  # none | tls (verified) | tls_insecure (encrypted, not verified)
    "tls_version": "auto",  # auto (1.2+) | 1.2 | 1.3
    "protocol": "3.1.1",  # 3.1 | 3.1.1 | 5
    "username": "",
    "client_id": "",  # "" = safydo-<hostname>
    "base_topic": "",  # "" = safydo/<hostname>
    "qos": 1,
    "retain": True,
    "keepalive": 30,
    "format": "json",  # json | text | csv
    "state_topics": True,
    "status_interval": 60,
    "commands": {g: d for g, (_, d) in GROUPS.items()},
    # Warnings about CPU, temperature, RAM and the main drive (health.py): the
    # state fields health and alerts, and a message on <base>/alert as each one
    # begins, changes and ends.
    "alerts": True,
    # Home Assistant MQTT discovery: the box appears in HA as a device with
    # its sensors, volume, switches and buttons (ha_configs()).
    "ha_discovery": False,
    "ha_prefix": "homeassistant",
}

TLS_FILES = {"ca": "ca.pem", "cert": "client.crt", "key": "client.key"}

# Fields of the compact state, published when they change.
STATE_FIELDS = (
    "state", "source", "station", "station_id", "title", "volume", "muted",
    "eq", "eq_preset", "live", "recording",
    "bt_enabled", "bt_connected", "bt_device", "bt_codec", "bt_bitrate",
    "radio_state", "radio_frequency_khz", "radio_name", "usb_mounted",
    "health", "alerts",
)
ALERT_FIELDS = ("health", "alerts")  # only with the "alerts" setting on

# Counters that move every second while something plays (and duration grows
# with the cache on FM and streams): they go out only with the periodic
# publish (status_interval), never as a change, or every topic would chatter.
PERIODIC_FIELDS = ("position", "duration")
# Sources that never end, whatever mpv reports as their length: the FM tuner
# and the Codec Zero inputs play an endless FIFO (player.live covers streams).
LIVE_SOURCES = ("radio", "codec", "cast")

_HA_PREFIX_RE = re.compile(r"^[A-Za-z0-9_\-]+(/[A-Za-z0-9_\-]+)*$")
_HA_NODE_RE = re.compile(r"[^A-Za-z0-9_\-]")

_HOST_RE = re.compile(r"^[A-Za-z0-9.\-:\[\]]{1,253}$")
_CLIENT_RE = re.compile(r"^[A-Za-z0-9_.\-]{0,64}$")
_NAME_RE = re.compile(r"^[a-z_]{1,32}$")
_API_PATH_RE = re.compile(r"^/api/[A-Za-z0-9_\-./:]*$")


class MqttError(ValueError):
    pass


# ---------------------------------------------------------------- formats

def _scalar(v: Any) -> str:
    if v is None:
        return ""
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    if isinstance(v, (dict, list)):
        return json.dumps(v, ensure_ascii=False, separators=(",", ":"))
    return str(v)


def encode(obj: Any, fmt: str) -> str:
    """json: as is. text: key=value lines (a list: one item per line).
    csv: a header row, then one row per record."""
    if fmt == "json":
        return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if fmt == "text":
        if isinstance(obj, dict):
            return "\n".join(f"{k}={_scalar(v)}" for k, v in obj.items())
        if isinstance(obj, list):
            return "\n".join(
                " ".join(f"{k}={_scalar(v)}" for k, v in o.items()) if isinstance(o, dict) else _scalar(o)
                for o in obj
            )
        return _scalar(obj)
    rows = obj if isinstance(obj, list) else [obj] if isinstance(obj, dict) else None
    if rows is None:
        return _scalar(obj)
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    if rows and all(isinstance(r, dict) for r in rows):
        keys: list[str] = []
        for r in rows:
            keys += [k for k in r if k not in keys]
        w.writerow(keys)
        for r in rows:
            w.writerow([_scalar(r.get(k)) for k in keys])
    else:
        for r in rows:
            w.writerow([_scalar(r)])
    return out.getvalue().rstrip("\n")


def _coerce(v: str) -> Any:
    """A text/csv argument as the type the API wants."""
    low = v.strip().lower()
    if low in ("true", "on", "yes"):
        return True
    if low in ("false", "off", "no"):
        return False
    try:
        return int(low)
    except ValueError:
        pass
    try:
        return float(low)
    except ValueError:
        return v.strip()


def parse_command(name_from_topic: str | None, payload: str) -> tuple[str, dict, Any]:
    """(command, args, correlation id). Any of the three formats is accepted,
    whatever `format` says: it only chooses what SAFYDO publishes."""
    raw = payload.strip()
    args: dict[str, Any] = {}
    cid = None
    if raw.startswith("{"):
        try:
            obj = json.loads(raw)
        except ValueError as exc:
            raise MqttError(f"bad JSON: {exc}") from None
        if not isinstance(obj, dict):
            raise MqttError("JSON command must be an object")
        cid = obj.pop("id", None)
        name = name_from_topic or obj.pop("cmd", None) or obj.pop("command", None)
        inner = obj.pop("args", None)
        args = dict(inner) if isinstance(inner, dict) else obj
        if inner is not None and not isinstance(inner, dict):
            args["value"] = inner
    elif name_from_topic:
        name = name_from_topic
        if raw:
            args = _kv_or_value(raw.split(), raw)
    else:
        if not raw:
            raise MqttError("empty command")
        first = raw.split(None, 1)[0]
        if "," in first:  # csv: cmd,arg,arg  or  cmd,key=value,...
            parts = next(csv.reader([raw]))
            name = parts[0].strip()
            rest = [p.strip() for p in parts[1:] if p.strip() != ""]
            args = _kv_or_value(rest, rest[0] if len(rest) == 1 else None)
            if len(rest) > 1 and "value" not in args and not all(_KEY_RE.match(p) for p in rest):
                args = {"value": rest[0], "values": rest}
        else:  # text: cmd value with spaces  or  cmd key=value key=value
            name, _, rest = raw.partition(" ")
            rest = rest.strip()
            args = _kv_or_value(rest.split(), rest) if rest else {}
    if not isinstance(name, str) or not _NAME_RE.match(name.strip().lower()):
        raise MqttError(f"unknown command {str(name)[:40]!r}")
    return name.strip().lower(), args, cid


_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,31}=")


def _kv_or_value(tokens: list[str], whole: str | None) -> dict:
    # key=value only when every token starts with a plain key: a URL with a
    # query string (?a=b) stays one value.
    if tokens and all(_KEY_RE.match(t) for t in tokens):
        return {k.strip(): _coerce(v) for k, _, v in (t.partition("=") for t in tokens)}
    return {"value": whole} if whole is not None else {}


def _onoff(args: dict, current: bool | None = None, default: bool | None = None) -> bool:
    v = args.get("value", args.get("on", args.get("enabled", default)))
    if isinstance(v, bool):
        return v
    if v is None:
        if default is not None:
            return default
        raise MqttError("say on, off or toggle")
    word = str(v).strip().lower()
    if word in ("on", "true", "1", "yes", "start"):
        return True
    if word in ("off", "false", "0", "no", "stop"):
        return False
    if word == "toggle" and current is not None:
        return not current
    raise MqttError(f"{word!r}: say on, off or toggle")


def _value(args: dict, *keys: str) -> Any:
    for k in keys + ("value",):
        if args.get(k) not in (None, ""):
            return args[k]
    raise MqttError(f"missing {keys[0] if keys else 'value'}")


def _freq_khz(v: Any) -> int:
    try:
        f = float(str(v).replace(",", "."))
    except ValueError:
        raise MqttError(f"bad frequency {v!r} (93.5 or 93500)") from None
    return int(round(f * 1000)) if f < 1000 else int(f)


# ---------------------------------------------------------------- state

def compact_state(s: dict) -> dict:
    p = s.get("player") or {}
    m = p.get("mpv") or {}
    saved = p.get("saved") or {}
    meta = saved.get("meta") or {}
    ti = m.get("track_info") or {}
    bt = s.get("bluetooth") or {}
    r = s.get("radio") or {}
    eq = p.get("eq") or {}
    rec = p.get("recording") or {}
    active = bool(m.get("running")) and not m.get("idle", True)
    state = "idle" if not active else "paused" if m.get("paused") else "playing"
    live = bool(p.get("live")) or (active and saved.get("source") in LIVE_SOURCES)
    return {
        "state": state,
        "source": saved.get("source") if active else "",
        "station": (meta.get("name") or ti.get("station") or "") if active else "",
        "station_id": (meta.get("id") or "") if active else "",
        "title": (ti.get("title") or m.get("title") or "") if active else "",
        "volume": round((p.get("volume_config") or 0) * p.get("volume_fade", 1)),
        "muted": bool(p.get("muted")),
        "eq": bool(eq.get("enabled")),
        "eq_preset": eq.get("id") or "",
        "live": live,
        "recording": bool(rec.get("active")),
        "position": round(m["position"]) if active and not live and isinstance(m.get("position"), (int, float)) else None,
        "duration": round(m["duration"]) if active and not live and isinstance(m.get("duration"), (int, float)) else None,
        "bt_enabled": bt.get("enabled", True) is not False,
        "bt_connected": bool(bt.get("connected")),
        "bt_device": bt.get("device") or "",
        "bt_codec": bt.get("codec") or "",
        "bt_bitrate": bt.get("bitrate") or "",
        "radio_state": r.get("state") or "",
        "radio_frequency_khz": r.get("frequency_khz"),
        "radio_name": r.get("name") or "",
        "usb_mounted": bool(p.get("usb_mounted")),
        "health": "critical" if any(a["level"] == "critical" for a in s.get("health") or []) else "warning" if s.get("health") else "ok",
        "alerts": ", ".join(a["id"] for a in s.get("health") or []),
    }


# ---------------------------------------------------------------- settings

def validate(cur: dict, body: dict) -> dict:
    """Merged settings, or MqttError. Unknown keys are refused, not dropped."""
    out = json.loads(json.dumps(cur))
    for key, val in body.items():
        if key in ("password", "clear_password"):
            continue
        if key not in DEFAULTS:
            raise MqttError(f"unknown setting {key!r}")
        if key == "commands":
            if not isinstance(val, dict) or any(g not in GROUPS or not isinstance(v, bool) for g, v in val.items()):
                raise MqttError("commands: {group: true|false}")
            out["commands"].update(val)
            continue
        default = DEFAULTS[key]
        if isinstance(default, bool):
            if not isinstance(val, bool):
                raise MqttError(f"{key}: true or false")
        elif isinstance(default, int):
            if isinstance(val, bool) or not isinstance(val, int):
                raise MqttError(f"{key}: a whole number")
        elif not isinstance(val, str):
            raise MqttError(f"{key}: text")
        out[key] = val.strip() if isinstance(val, str) else val
    o = out
    if o["host"] and not _HOST_RE.match(o["host"]):
        raise MqttError("host: a name or an IP address, no scheme (mqtts:// is set by Security)")
    if not 1 <= o["port"] <= 65535:
        raise MqttError("port: 1-65535")
    if o["transport"] not in ("tcp", "websockets"):
        raise MqttError("transport: tcp or websockets")
    if not o["ws_path"].startswith("/") or len(o["ws_path"]) > 128:
        raise MqttError("WebSocket path must start with /")
    if o["security"] not in ("none", "tls", "tls_insecure"):
        raise MqttError("security: none, tls or tls_insecure")
    if o["tls_version"] not in ("auto", "1.2", "1.3"):
        raise MqttError("TLS version: auto, 1.2 or 1.3")
    if o["protocol"] not in ("3.1", "3.1.1", "5"):
        raise MqttError("protocol: 3.1, 3.1.1 or 5")
    if len(o["username"]) > 128:
        raise MqttError("user name too long")
    if not _CLIENT_RE.match(o["client_id"]):
        raise MqttError("client id: up to 64 of A-Z a-z 0-9 _ . -")
    bt = o["base_topic"]
    if bt and (len(bt) > 128 or any(c in bt for c in "+#\x00") or bt.startswith("/") or bt.endswith("/")):
        raise MqttError("base topic: no + or #, no leading or trailing /")
    if o["qos"] not in (0, 1, 2):
        raise MqttError("QoS: 0, 1 or 2")
    if not 5 <= o["keepalive"] <= 3600:
        raise MqttError("keepalive: 5-3600 s")
    if not 5 <= o["status_interval"] <= 3600:
        raise MqttError("status interval: 5-3600 s")
    if o["format"] not in ("json", "text", "csv"):
        raise MqttError("format: json, text or csv")
    if len(o["ha_prefix"]) > 64 or not _HA_PREFIX_RE.match(o["ha_prefix"]):
        raise MqttError("Home Assistant prefix: letters, digits, _ - and /, no + or #")
    return out


# ------------------------------------------------------- Home Assistant

# (component, object, name, extra). Sensors are always offered; anything that
# sends a command only when its group is allowed (the command's own group).
_HA_SENSORS = (
    ("sensor", "state", "State", {"icon": "mdi:play-pause"}),
    ("sensor", "station", "Station", {"icon": "mdi:radio"}),
    ("sensor", "title", "Title", {"icon": "mdi:music-note"}),
    ("sensor", "source", "Source", {"icon": "mdi:import", "entity_category": "diagnostic"}),
    ("sensor", "bt_device", "Speaker", {"icon": "mdi:speaker-bluetooth"}),
    ("sensor", "bt_codec", "Bluetooth codec", {"icon": "mdi:bluetooth-audio", "entity_category": "diagnostic"}),
    ("binary_sensor", "bt_connected", "Speaker connected", {"device_class": "connectivity"}),
    ("binary_sensor", "recording", "Recording", {"icon": "mdi:record-rec"}),
    ("sensor", "health", "Health", {"icon": "mdi:heart-pulse", "entity_category": "diagnostic"}),
    ("sensor", "alerts", "Warnings", {"icon": "mdi:alert-outline", "entity_category": "diagnostic"}),
)
_HA_SWITCHES = (  # (object, state field, command, name, icon)
    ("muted", "muted", "mute", "Mute", "mdi:volume-off"),
    ("eq", "eq", "eq", "Equalizer", "mdi:equalizer"),
    ("bluetooth", "bt_enabled", "bt_power", "Bluetooth", "mdi:bluetooth"),
    ("record", "recording", "record", "Record", "mdi:record-rec"),
)
_HA_BUTTONS = (  # (command, name, icon)
    ("toggle", "Play/pause", "mdi:play-pause"),
    ("stop", "Stop", "mdi:stop"),
    ("next_station", "Next station", "mdi:skip-next"),
    ("prev_station", "Previous station", "mdi:skip-previous"),
)


def _board_model() -> str:
    try:
        for line in Path("/run/audio-player/platform").read_text().splitlines():
            if line.startswith("model="):
                return line.split("=", 1)[1].strip()[:80]
    except OSError:
        pass
    return "Raspberry Pi"


def ha_configs(s: dict, base: str, host: str, model: str = "Raspberry Pi") -> dict[str, str]:
    """Discovery topic -> config JSON, for HA's MQTT integration. Commands go to
    <base>/cmd/<name> as plain text, state comes from <base>/state/<field>."""
    node = _HA_NODE_RE.sub("_", host) or "safydo"
    prefix = s.get("ha_prefix") or "homeassistant"
    allowed = lambda name: bool(s["commands"].get(COMMANDS[name].group)) if name in COMMANDS else False  # noqa: E731
    device = {"identifiers": [f"safydo_{node}"], "name": host, "manufacturer": "SAFYDO", "model": model}
    common = {
        "availability_topic": f"{base}/availability",
        "payload_available": "online",
        "payload_not_available": "offline",
        "device": device,
    }
    out: dict[str, dict] = {}

    def add(component: str, obj: str, cfg: dict) -> None:
        cfg = {**cfg, **common, "unique_id": f"safydo_{node}_{obj}"}
        out[f"{prefix}/{component}/{node}/{obj}/config"] = cfg

    for component, field, name, extra in _HA_SENSORS:
        if field in ALERT_FIELDS and not s.get("alerts", True):
            continue
        cfg = {"name": name, "state_topic": f"{base}/state/{field}", **extra}
        if component == "binary_sensor":
            cfg.update(payload_on="true", payload_off="false")
        add(component, field, cfg)
    if allowed("volume"):
        add("number", "volume", {
            "name": "Volume", "icon": "mdi:volume-high", "min": 0, "max": 100, "step": 1, "mode": "slider",
            "state_topic": f"{base}/state/volume", "command_topic": f"{base}/cmd/volume",
        })
    for obj, field, cmd, name, icon in _HA_SWITCHES:
        if allowed(cmd):
            add("switch", obj, {
                "name": name, "icon": icon,
                "state_topic": f"{base}/state/{field}", "state_on": "true", "state_off": "false",
                "command_topic": f"{base}/cmd/{cmd}", "payload_on": "on", "payload_off": "off",
            })
    for cmd, name, icon in _HA_BUTTONS:
        if allowed(cmd):
            add("button", cmd, {"name": name, "icon": icon, "command_topic": f"{base}/cmd/{cmd}", "payload_press": "press"})
    return {t: json.dumps(c, separators=(",", ":")) for t, c in out.items()}


def _write_private(path: Path, data: bytes) -> None:
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, 0o600)
    os.replace(tmp, path)


def _describe(exc: BaseException) -> str:
    if isinstance(exc, ssl.SSLCertVerificationError):
        return f"certificate not trusted ({exc.verify_message or exc}). Upload the broker's CA, or pick TLS without verification"
    if isinstance(exc, ssl.SSLError):
        return f"TLS failed: {exc.reason or exc}. Is the port a TLS port (often 8883)?"
    if isinstance(exc, socket.gaierror):
        return "host not found"
    if isinstance(exc, ConnectionRefusedError):
        return "connection refused: nothing listens on that port"
    if isinstance(exc, (socket.timeout, TimeoutError)):
        return "no answer (timeout)"
    if isinstance(exc, OSError) and exc.strerror:
        return exc.strerror
    return f"{type(exc).__name__}: {exc}"


_CONNACK = {
    1: "broker refused the protocol version",
    2: "client id refused",
    3: "broker unavailable",
    4: "bad user name or password",
    5: "not authorised",
    128: "unspecified error",
    132: "protocol version not supported",
    133: "client id refused",
    134: "bad user name or password",
    135: "not authorised",
    136: "server unavailable",
    137: "server busy",
    138: "banned",
    140: "bad authentication method",
}


def _rc(rc: Any) -> int:
    try:
        return int(getattr(rc, "value", rc))
    except (TypeError, ValueError):
        return -1


# ---------------------------------------------------------------- bridge

class MqttBridge:
    def __init__(
        self,
        state_dir: Path,
        status_fn: Callable[[], dict],
        local_fn: Callable[[str, dict], Any],
    ) -> None:
        self.dir = Path(state_dir) / "mqtt"
        self.status_fn = status_fn
        self.local_fn = local_fn
        self._lock = threading.RLock()
        self._gen = 0
        self._client = None
        self._connected = threading.Event()
        self._status: dict[str, Any] = {"state": "disabled", "detail": "", "since": time.time()}
        self._counts = {"received": 0, "published": 0, "refused": 0}
        self._last_cmd: dict | None = None
        self._jobs: queue.Queue = queue.Queue(maxsize=64)
        self._state: dict | None = None
        self._streams_cache: tuple[float, list] = (0.0, [])

    # -- settings ----------------------------------------------------------
    def _settings_path(self) -> Path:
        return self.dir / "settings.json"

    def _ensure_dir(self) -> None:
        self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        os.chmod(self.dir, 0o700)

    def load(self) -> dict:
        s = json.loads(json.dumps(DEFAULTS))
        try:
            saved = json.loads(self._settings_path().read_text())
            if isinstance(saved, dict):
                for k, v in saved.items():
                    if k == "commands" and isinstance(v, dict):
                        s["commands"].update({g: bool(b) for g, b in v.items() if g in GROUPS})
                    elif k in DEFAULTS or k == "password":
                        s[k] = v
        except (OSError, ValueError):
            pass
        return s

    def _save(self, s: dict) -> None:
        self._ensure_dir()
        _write_private(self._settings_path(), json.dumps(s, indent=2).encode())

    def hostname(self) -> str:
        return socket.gethostname().split(".")[0] or "safydo"

    def base(self, s: dict) -> str:
        return s.get("base_topic") or f"safydo/{self.hostname()}"

    def client_id(self, s: dict) -> str:
        return s.get("client_id") or f"safydo-{self.hostname()}"

    def _ha_publish(self, cl, s: dict, base: str) -> None:
        """Publish the discovery configs (retained), and clear the ones published
        before that are no longer wanted (discovery off, another prefix or base
        topic, a command group switched off): an empty retained message makes
        HA delete the entity. What was published is remembered in ha.json."""
        marker = self.dir / "ha.json"
        try:
            before = set(json.loads(marker.read_text()))
        except (OSError, ValueError, TypeError):
            before = set()
        now = ha_configs(s, base, self.hostname(), _board_model()) if s.get("ha_discovery") else {}
        try:
            for topic in sorted(before - set(now)):
                cl.publish(topic, "", qos=s["qos"], retain=True)
            for topic, payload in now.items():
                cl.publish(topic, payload, qos=s["qos"], retain=True)
            self._counts["published"] += len(now) + len(before - set(now))
            if now or before:
                self._ensure_dir()
                _write_private(marker, json.dumps(sorted(now)).encode())
        except Exception as exc:  # noqa: BLE001 — discovery must not end the connection
            print(f"mqtt: discovery: {exc!r}", flush=True)

    def public(self) -> dict:
        """Settings for the UI: never the password or the key, only whether set."""
        s = self.load()
        pw = s.pop("password", "")
        s["password_set"] = bool(pw)
        s["effective_base_topic"] = self.base(s)
        s["effective_client_id"] = self.client_id(s)
        s["tls_files"] = {k: (self.dir / f).is_file() for k, f in TLS_FILES.items()}
        s["groups"] = {g: label for g, (label, _) in GROUPS.items()}
        s["catalogue"] = [
            {"name": n, "group": c.group, "help": c.help, "args": c.args} for n, c in COMMANDS.items()
        ]
        s["status"] = self.status()
        try:
            import paho.mqtt  # noqa: F401
            from paho.mqtt import __version__ as v

            s["paho"] = v
        except ImportError:
            s["paho"] = None
        return s

    def update(self, body: dict) -> dict:
        with self._lock:
            cur = self.load()
            new = validate(cur, body)
            if "password" in body:
                pw = body["password"]
                if not isinstance(pw, str) or len(pw) > 256:
                    raise MqttError("password: text, at most 256 characters")
                new["password"] = pw
            elif body.get("clear_password"):
                new["password"] = ""
            else:
                new["password"] = cur.get("password", "")
            self._save(new)
        self.apply()
        return self.public()

    def set_tls_file(self, kind: str, data: bytes | None) -> dict:
        if kind not in TLS_FILES:
            raise MqttError("ca, cert or key")
        path = self.dir / TLS_FILES[kind]
        if data is None:
            try:
                path.unlink()
            except FileNotFoundError:
                pass
        else:
            if len(data) > 64 * 1024 or b"-----BEGIN " not in data:
                raise MqttError("expected a PEM file (-----BEGIN ...), at most 64 KB")
            if kind == "key" and b"ENCRYPTED" in data:
                raise MqttError("the key is password-protected; export it without a passphrase")
            if kind != "key" and b"PRIVATE KEY" in data:
                raise MqttError("that is a private key; upload it as the client key")
            self._ensure_dir()
            _write_private(path, data)
        if self.load().get("security") != "none":
            self.apply()
        return self.public()

    # -- status --------------------------------------------------------------
    def _set_status(self, state: str, detail: str = "") -> None:
        with self._lock:
            if self._status.get("state") != state or self._status.get("detail") != detail:
                self._status = {"state": state, "detail": detail, "since": time.time()}
                print(f"mqtt: {state}{': ' + detail if detail else ''}", flush=True)

    def status(self) -> dict:
        with self._lock:
            return {**self._status, **self._counts, "last_command": self._last_cmd}

    # -- lifecycle -----------------------------------------------------------
    def start(self) -> None:
        self.apply()

    def stop(self) -> None:
        with self._lock:
            self._gen += 1
            client, self._client = self._client, None
        self._drain()
        self._goodbye(client)

    def _drain(self) -> None:
        while True:
            try:
                self._jobs.get_nowait()
            except queue.Empty:
                return

    def apply(self) -> None:
        """(Re)start from the saved settings. Called on every change."""
        s = self.load()
        with self._lock:
            self._gen += 1
            gen = self._gen
            client, self._client = self._client, None
        self._drain()
        self._goodbye(client)
        self._connected.clear()
        self._state = None
        if not s["enabled"]:
            self._set_status("disabled")
            return
        if not s["host"]:
            self._set_status("error", "no broker set")
            return
        try:
            import paho.mqtt.client  # noqa: F401
        except ImportError:
            self._set_status("error", "python3-paho-mqtt is not installed (run install.sh)")
            return
        self._set_status("connecting", f"{s['host']}:{s['port']}")
        threading.Thread(target=self._run, args=(gen, s), daemon=True, name="mqtt").start()
        threading.Thread(target=self._worker, args=(gen,), daemon=True, name="mqtt-cmd").start()

    def _current(self, gen: int) -> bool:
        return gen == self._gen

    def _goodbye(self, client) -> None:
        if client is None:
            return
        try:
            s = getattr(client, "_safydo_settings", None)
            if s and client.is_connected():
                client.publish(f"{self.base(s)}/availability", "offline", qos=s["qos"], retain=True).wait_for_publish(2)
            client.disconnect()
        except Exception:  # noqa: BLE001 — the broker's last will says offline instead
            pass
        try:
            client.loop_stop()
        except Exception:  # noqa: BLE001
            pass

    def _make_client(self, s: dict):
        import paho.mqtt.client as mqtt

        proto = {"3.1": mqtt.MQTTv31, "3.1.1": mqtt.MQTTv311, "5": mqtt.MQTTv5}[s["protocol"]]
        kw: dict[str, Any] = {"client_id": self.client_id(s), "protocol": proto, "transport": s["transport"]}
        if hasattr(mqtt, "CallbackAPIVersion"):
            c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, **kw)
        else:
            c = mqtt.Client(**kw)
        if s["transport"] == "websockets":
            c.ws_set_options(path=s["ws_path"])
        if s["username"]:
            c.username_pw_set(s["username"], s.get("password") or None)
        if s["security"] != "none":
            ca = self.dir / TLS_FILES["ca"]
            ctx = ssl.create_default_context(cafile=str(ca) if ca.is_file() else None)
            # Python 3.13 turned on VERIFY_X509_STRICT, which refuses the usual
            # home-made broker CA (`openssl req -x509` sets no keyUsage). The
            # chain and the host name are still checked.
            ctx.verify_flags &= ~getattr(ssl, "VERIFY_X509_STRICT", 0)
            ctx.minimum_version = ssl.TLSVersion.TLSv1_2
            if s["tls_version"] == "1.2":
                ctx.maximum_version = ssl.TLSVersion.TLSv1_2
            elif s["tls_version"] == "1.3":
                ctx.minimum_version = ssl.TLSVersion.TLSv1_3
            cert, key = self.dir / TLS_FILES["cert"], self.dir / TLS_FILES["key"]
            if cert.is_file():
                ctx.load_cert_chain(str(cert), str(key) if key.is_file() else None)
            if s["security"] == "tls_insecure":
                ctx.check_hostname = False
                ctx.verify_mode = ssl.CERT_NONE
            c.tls_set_context(ctx)
            if s["security"] == "tls_insecure":
                c.tls_insecure_set(True)
        base = self.base(s)
        c.will_set(f"{base}/availability", "offline", qos=s["qos"], retain=True)
        c.reconnect_delay_set(1, 60)
        c._safydo_settings = s  # type: ignore[attr-defined]
        return c

    def _run(self, gen: int, s: dict) -> None:
        base = self.base(s)
        try:
            client = self._make_client(s)
        except Exception as exc:  # noqa: BLE001 — bad cert files etc.
            self._set_status("error", _describe(exc))
            return

        def on_connect(cl, userdata, flags, rc, *props):
            if not self._current(gen):
                return
            code = _rc(rc)
            if code != 0:
                self._set_status("error", _CONNACK.get(code, f"refused ({code})"))
                if code in (4, 5, 134, 135, 138, 140):
                    cl.disconnect()  # a wrong password must not hammer the broker; retried below
                return
            q = s["qos"]
            cl.subscribe([(f"{base}/cmd", q), (f"{base}/cmd/+", q)])
            cl.publish(f"{base}/availability", "online", qos=q, retain=True)
            cl.publish(f"{base}/info", json.dumps({
                "hostname": self.hostname(), "client_id": self.client_id(s), "base_topic": base,
                "format": s["format"],
                "commands": sorted(n for n, c in COMMANDS.items() if s["commands"].get(c.group)),
            }), qos=q, retain=True)
            self._ha_publish(cl, s, base)
            if not s["alerts"]:  # switched off: nothing retained stays behind
                for k in ALERT_FIELDS:
                    cl.publish(f"{base}/state/{k}", "", qos=q, retain=True)
            self._alerts = {}
            self._connected.set()
            self._state = None  # republish everything
            self._set_status("connected", f"{s['host']}:{s['port']}{' (TLS)' if s['security'] != 'none' else ''}")

        def on_disconnect(cl, userdata, *args):
            self._connected.clear()
            if not self._current(gen):
                return
            rc = _rc(args[1] if len(args) >= 3 else args[0] if args else 0)
            if self._status.get("state") == "error":
                return  # keep the reason (bad password, ...)
            self._set_status("connecting", f"connection lost ({rc}), retrying" if rc else "reconnecting")

        def on_message(cl, userdata, msg):
            if not self._current(gen):
                return
            try:
                # Never replay old commands; an empty payload is how a retained
                # message is cleared, not a command.
                if msg.retain or not msg.payload.strip():
                    return
                name = None
                if msg.topic != f"{base}/cmd":
                    name = msg.topic[len(base) + 5:]
                    if "/" in name:
                        return
                if len(msg.payload) > MAX_PAYLOAD:
                    self._reply(cl, s, {"cmd": name or "?", "ok": False, "detail": "payload too large"})
                    return
                payload = msg.payload.decode("utf-8", "replace")
                with self._lock:
                    self._counts["received"] += 1
                try:
                    self._jobs.put_nowait((gen, name, payload))
                except queue.Full:
                    self._reply(cl, s, {"cmd": name or "?", "ok": False, "detail": "busy: too many commands queued"})
            except Exception as exc:  # noqa: BLE001 — never let a bad message kill the MQTT loop
                print(f"mqtt: ignored message on {msg.topic!r}: {exc!r}", flush=True)

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        with self._lock:
            if not self._current(gen):
                return
            self._client = client
            self._s = s

        delay = 2.0
        while self._current(gen):
            try:
                client.connect(s["host"], s["port"], keepalive=s["keepalive"])
                break
            except Exception as exc:  # noqa: BLE001
                self._set_status("error", f"{_describe(exc)}; retrying in {int(delay)} s")
                self._sleep(gen, delay)
                delay = min(delay * 2, 60.0)
        if not self._current(gen):
            # Settings changed while connect() blocked: this socket is no longer
            # wanted, and two clients with one id would keep kicking each other.
            try:
                client.disconnect()
            except Exception:  # noqa: BLE001
                pass
            return
        client.loop_start()

        last_full = 0.0
        last_auth_retry = time.time()
        while self._current(gen):
            self._sleep(gen, 1.0)
            if not self._current(gen):
                break
            if not client.is_connected():
                # Stopped on purpose after a refused login: try again now and then.
                if self._status.get("state") == "error" and time.time() - last_auth_retry > 120:
                    last_auth_retry = time.time()
                    try:
                        client.loop_stop()
                        client.reconnect()
                    except Exception as exc:  # noqa: BLE001
                        if self._current(gen):
                            self._set_status("error", _describe(exc))
                        continue
                    if not self._current(gen):
                        # Settings changed while reconnect() blocked: same rule
                        # as the first connect, never two clients with one id.
                        try:
                            client.disconnect()
                        except Exception:  # noqa: BLE001
                            pass
                        break
                    client.loop_start()
                continue
            try:
                self._publish_state(client, s, force_full=time.time() - last_full >= s["status_interval"])
                if self._full_sent:
                    last_full = time.time()
            except Exception as exc:  # noqa: BLE001 — a status read must never end the bridge
                print(f"mqtt: state: {exc!r}", flush=True)

    def _sleep(self, gen: int, seconds: float) -> None:
        end = time.time() + seconds
        while self._current(gen):
            left = end - time.time()
            if left <= 0:
                return
            time.sleep(min(0.25, left))

    _full_sent = False

    def _publish_state(self, client, s: dict, force_full: bool) -> None:
        status = self.status_fn()
        state = compact_state(status)
        if s["alerts"]:
            self._publish_alerts(client, s, status.get("health") or [])
        else:
            state = {k: v for k, v in state.items() if k not in ALERT_FIELDS}
        prev = self._state
        base, q, keep = self.base(s), s["qos"], s["retain"]
        changed = [k for k in STATE_FIELDS if k in state and (prev is None or prev.get(k) != state.get(k))]
        self._full_sent = False
        if s["state_topics"] or s.get("ha_discovery"):  # HA reads state/<field>
            # The counters only on schedule (and on the first publish).
            periodic = [k for k in PERIODIC_FIELDS if force_full or prev is None]
            for k in changed + periodic:
                client.publish(f"{base}/state/{k}", _scalar(state.get(k)), qos=q, retain=keep)
                self._counts["published"] += 1
        if changed or force_full:
            client.publish(f"{base}/status", encode(state, s["format"]), qos=q, retain=keep)
            self._counts["published"] += 1
            self._full_sent = True
        self._state = state

    _alerts: dict = {}

    def _publish_alerts(self, client, s: dict, alerts: list[dict]) -> None:
        """One message as a warning begins, gets worse or better, and ends."""
        now = {a["id"]: a for a in alerts}
        for which in [*now, *(w for w in self._alerts if w not in now)]:
            a, old = now.get(which), self._alerts.get(which)
            if a and old and a["level"] == old["level"]:
                continue
            body = ({k: a[k] for k in ("id", "level", "value", "limit", "unit", "text")} if a else
                    {"id": which, "level": "ok", "text": f"{old['name']}: back to normal."})
            client.publish(f"{self.base(s)}/alert", encode(body, s["format"]), qos=s["qos"], retain=False)
            self._counts["published"] += 1
        self._alerts = now

    def _reply(self, client, s: dict, result: dict) -> None:
        try:
            client.publish(f"{self.base(s)}/result", encode(result, s["format"]), qos=s["qos"], retain=False)
            self._counts["published"] += 1
        except Exception:  # noqa: BLE001
            pass

    # -- commands --------------------------------------------------------------
    def _worker(self, gen: int) -> None:
        while self._current(gen):
            try:
                job_gen, name, payload = self._jobs.get(timeout=0.5)
            except queue.Empty:
                continue
            if job_gen != gen:
                continue  # queued under older settings: never replayed later
            if not self._current(gen):
                break
            client, s = self._client, getattr(self, "_s", None)
            if client is None or s is None:
                continue
            result = self.execute(s, name, payload, client)
            if result is not None:
                self._reply(client, s, result)

    def execute(self, s: dict, topic_name: str | None, payload: str, client=None) -> dict:
        cid = None
        cmd_name = topic_name or "?"
        try:
            cmd_name, args, cid = parse_command(topic_name, payload)
            c = COMMANDS.get(cmd_name)
            if c is None:
                raise MqttError(f"unknown command {cmd_name!r} (see {self.base(s)}/info)")
            if not s["commands"].get(c.group):
                with self._lock:
                    self._counts["refused"] += 1
                raise MqttError(f"'{c.group}' commands are switched off in Settings → MQTT")
            ctx = _Ctx(self, s, client)
            detail = c.fn(ctx, args)
            res = {"cmd": cmd_name, "ok": True, "detail": _scalar(detail) if detail is not None else "ok"}
        except MqttError as exc:
            res = {"cmd": cmd_name, "ok": False, "detail": str(exc)}
        except Exception as exc:  # noqa: BLE001
            res = {"cmd": cmd_name, "ok": False, "detail": f"{type(exc).__name__}: {exc}"}
        # Topic segments and ids come from anyone on the broker: shown in the UI
        # and logged, so no control or bidi characters, bounded length.
        res["cmd"] = display(str(res["cmd"]))[:40]
        res["detail"] = display(str(res["detail"]))[:300]
        if cid is not None:
            res["id"] = cid if isinstance(cid, (int, float)) and not isinstance(cid, bool) else display(str(cid))[:64]
        with self._lock:
            self._last_cmd = {**res, "at": time.time()}
        print(f"mqtt: {cmd_name} -> {'ok' if res['ok'] else res['detail']}", flush=True)
        return res


class _Ctx:
    def __init__(self, bridge: MqttBridge, s: dict, client) -> None:
        self.b, self.s, self.client = bridge, s, client

    def call(self, method: str, path: str, body: Any = None, timeout: float = 120) -> Any:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(API + path, data=data, method=method)
        if data is not None:
            req.add_header("Content-Type", "application/json")
        token = os.environ.get("PLAYER_API_TOKEN", "")
        if token:
            req.add_header("X-Safydo-Token", token)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
        except urllib.error.HTTPError as exc:
            detail = exc.reason
            try:
                d = json.loads(exc.read() or b"{}").get("detail")
                if d:
                    detail = d if isinstance(d, str) else json.dumps(d)
            except (ValueError, AttributeError):
                pass
            raise MqttError(f"{detail} ({exc.code})") from None
        except urllib.error.URLError as exc:
            raise MqttError(f"backend not answering: {exc.reason}") from None
        try:
            return json.loads(raw) if raw else None
        except ValueError:
            return raw.decode("utf-8", "replace")

    def state(self) -> dict:
        return compact_state(self.b.status_fn())

    def publish_data(self, what: str, data: Any) -> None:
        if self.client is not None:
            self.client.publish(
                f"{self.b.base(self.s)}/data/{what}", encode(data, self.s["format"]), qos=self.s["qos"], retain=False
            )

    def find_station(self, ref: Any) -> dict:
        streams = self.call("GET", "/api/streams") or []
        ref_s = str(ref).strip()
        if ref_s.isdigit() and 1 <= int(ref_s) <= len(streams) and not any(x.get("id") == ref_s for x in streams):
            return streams[int(ref_s) - 1]
        low = ref_s.casefold()
        for key in ("id", "name"):
            for x in streams:
                if str(x.get(key, "")).casefold() == low:
                    return x
        hits = [x for x in streams if low in str(x.get("name", "")).casefold()]
        if len(hits) == 1:
            return hits[0]
        if hits:
            raise MqttError(f"{ref_s!r} matches {len(hits)} stations: " + ", ".join(h["name"] for h in hits[:5]))
        raise MqttError(f"no station {ref_s!r}")


# ---------------------------------------------------------------- commands

class _Cmd:
    def __init__(self, name, group, help, args, fn) -> None:
        self.name, self.group, self.help, self.args, self.fn = name, group, help, args, fn


COMMANDS: dict[str, _Cmd] = {}


def _cmd(name: str, group: str, help: str, args: str = ""):
    def deco(fn):
        COMMANDS[name] = _Cmd(name, group, help, args, fn)
        return fn

    return deco


def _simple(name: str, group: str, help: str, method: str, path: str) -> None:
    COMMANDS[name] = _Cmd(name, group, help, "", lambda ctx, a: (ctx.call(method, path), None)[1])


# playback
@_cmd("play", "playback", "Play: resume the pause, or the last source when idle; with a station, that station", "[station]")
def _play(ctx: _Ctx, a: dict):
    if a.get("value") not in (None, "") or a.get("station"):
        return _play_stream(ctx, a)
    st = ctx.state()["state"]
    if st == "paused":
        ctx.call("POST", "/api/transport/resume")
    elif st == "idle":
        ctx.call("POST", "/api/play/resume")
    return None


_simple("pause", "playback", "Pause", "POST", "/api/transport/pause")
_simple("resume", "playback", "Resume after a pause", "POST", "/api/transport/resume")
_simple("stop", "playback", "Stop", "POST", "/api/transport/stop")
_simple("next", "playback", "Next entry of the queue / playlist", "POST", "/api/transport/next")
_simple("prev", "playback", "Previous entry of the queue / playlist", "POST", "/api/transport/prev")
_simple("live", "playback", "Back to live (after a rewind)", "POST", "/api/transport/live")
_simple("snooze", "playback", "Snooze the alarm that is ringing (stop ends it)", "POST", "/api/alarms/snooze")


@_cmd("sleep", "playback", "Sleep timer: minutes (0 = off), and what then: fade, stop or shutdown", "minutes, action")
def _sleep_timer(ctx: _Ctx, a: dict):
    try:
        minutes = int(float(_value(a, "minutes")))
    except (ValueError, OverflowError):
        raise MqttError("sleep: minutes") from None
    # Judged where the timer is: without an action it keeps the running one's.
    ctx.call("PUT", "/api/timers/sleep", {
        "minutes": minutes, "action": a.get("action"), "allow_shutdown": bool(ctx.s["commands"].get("system")),
    })


_simple("resume_last", "playback", "Play the last source again", "POST", "/api/play/resume")


@_cmd("toggle", "playback", "Play/pause")
def _toggle(ctx: _Ctx, a: dict):
    ctx.b.local_fn("play_pause", {})


@_cmd("seek", "playback", "Go to a position in seconds", "seconds")
def _seek(ctx: _Ctx, a: dict):
    try:
        pos = float(_value(a, "position", "seconds"))
    except ValueError:
        raise MqttError("seek: seconds") from None
    ctx.call("POST", "/api/transport/seek", {"position": pos})


for _n, _fwd, _fav, _h in (
    ("next_station", True, False, "Next station of the list"),
    ("prev_station", False, False, "Previous station of the list"),
    ("next_favorite", True, True, "Next favourite station"),
    ("prev_favorite", False, True, "Previous favourite station"),
):
    COMMANDS[_n] = _Cmd(_n, "playback", _h, "", lambda ctx, a, n=_n: ctx.b.local_fn(n, {}))


# sources
@_cmd("play_stream", "sources", "Play a station by id, name, part of the name, or list number", "station")
def _play_stream(ctx: _Ctx, a: dict):
    st = ctx.find_station(_value(a, "station", "id", "name"))
    ctx.call("POST", f"/api/play/stream/{urllib.parse.quote(st['id'], safe='')}")
    return st.get("name")


@_cmd("play_url", "sources", "Play any stream URL", "url [name]")
def _play_url(ctx: _Ctx, a: dict):
    url = str(_value(a, "url")).strip()
    if not re.match(r"^https?://", url):
        raise MqttError("play_url: http(s) URL")
    body = {"url": url}
    vals = a.get("values") or []
    name = a.get("name") or (vals[1] if len(vals) > 1 else None)
    if name:
        body["name"] = str(name)
    ctx.call("POST", "/api/play/url", body)


@_cmd("play_link", "sources", "Play a saved web link by id", "id")
def _play_link(ctx: _Ctx, a: dict):
    ctx.call("POST", f"/api/play/link/{urllib.parse.quote(str(_value(a, 'id')), safe='')}")


@_cmd("play_playlist", "sources", "Play a web-link playlist by id or name", "playlist [start]")
def _play_playlist(ctx: _Ctx, a: dict):
    ref = str(_value(a, "playlist", "id", "name"))
    pls = (ctx.call("GET", "/api/links") or {}).get("playlists") or []
    hit = next((p for p in pls if p.get("id") == ref), None) or next(
        (p for p in pls if str(p.get("name", "")).casefold() == ref.casefold()), None
    )
    if hit is None:
        raise MqttError(f"no playlist {ref!r}")
    start = int(a.get("start") or 0)
    ctx.call("POST", f"/api/play/link-playlist/{urllib.parse.quote(hit['id'], safe='')}?start={start}")
    return hit.get("name")


@_cmd("play_file", "sources", "Play a file or folder path (USB or network drive)", "path")
def _play_file(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/play/file", {"path": str(_value(a, "path"))})


@_cmd("play_recording", "sources", "Play a recording by id", "id")
def _play_recording(ctx: _Ctx, a: dict):
    ctx.call("POST", f"/api/play/recording/{urllib.parse.quote(str(_value(a, 'id')), safe='')}")


_simple("usb_scan", "sources", "Rescan the USB stick", "POST", "/api/usb/scan")


# volume
@_cmd("volume", "volume", "Set the volume 0-100", "0-100")
def _volume(ctx: _Ctx, a: dict):
    try:
        level = int(float(_value(a, "level")))
    except ValueError:
        raise MqttError("volume: 0-100") from None
    ctx.call("PUT", "/api/volume", {"level": max(0, min(100, level))})


def _step_volume(ctx: _Ctx, a: dict, sign: int):
    step = int(float(a.get("value") or a.get("step") or 5))
    now = int(ctx.state().get("volume") or 0)
    ctx.call("PUT", "/api/volume", {"level": max(0, min(100, now + sign * step))})
    return max(0, min(100, now + sign * step))


COMMANDS["volume_up"] = _Cmd("volume_up", "volume", "Volume up (default 5)", "[step]", lambda c, a: _step_volume(c, a, 1))
COMMANDS["volume_down"] = _Cmd("volume_down", "volume", "Volume down (default 5)", "[step]", lambda c, a: _step_volume(c, a, -1))


@_cmd("mute", "volume", "Mute every output", "on|off|toggle")
def _mute(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/mute", {"muted": _onoff(a, ctx.state()["muted"], default=True)})


@_cmd("volume_follow", "volume", "Follow the speaker's own volume buttons", "on|off")
def _follow(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/volume/follow", {"enabled": _onoff(a)})


# sound
@_cmd("eq", "sound", "Equalizer on/off", "on|off|toggle")
def _eq(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/eq/enabled", {"enabled": _onoff(a, ctx.state()["eq"])})


@_cmd("eq_preset", "sound", "Equalizer preset by id (flat, speaker, headphone, custom...)", "preset")
def _eq_preset(ctx: _Ctx, a: dict):
    ctx.call("PUT", f"/api/eq/preset/{urllib.parse.quote(str(_value(a, 'preset', 'id')), safe='')}")


def _settings_body(a: dict) -> dict:
    body = {k: v for k, v in a.items() if k not in ("value", "values")}
    if not body:
        raise MqttError("give settings as key=value or a JSON object")
    return body


@_cmd("outputs", "sound", "Sound Processing settings (together, bt_delay_ms, wired_delay_ms, hdmi_delay_ms, bt_pan, ...)", "key=value ...")
def _outputs(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/outputs", _settings_body(a))


@_cmd("codec", "sound", "Codec Zero switches and levels (line_out, speaker, line_in, mic, *_db)", "key=value ...")
def _codec(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/codec", _settings_body(a))


@_cmd("usb_audio", "sound", "USB sound card (enabled, device, level_db, pan)", "key=value ...")
def _usb_audio(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/usb-audio", _settings_body(a))


@_cmd("hdmi", "sound", "HDMI screen (picture, sound, resolution, level_db)", "key=value ...")
def _hdmi(ctx: _Ctx, a: dict):
    ctx.call("PUT", "/api/hdmi", _settings_body(a))


_simple("outputs_test", "sound", "Wired channel test (left, then right)", "POST", "/api/outputs/test")


def _codec_input(ctx: _Ctx, a: dict, which: str):
    if _onoff(a, default=True):
        ctx.call("POST", "/api/codec/play", {"input": which})
    else:
        ctx.call("POST", "/api/codec/stop")


COMMANDS["line_in"] = _Cmd("line_in", "sound", "Play the Codec Zero line in", "on|off", lambda c, a: _codec_input(c, a, "line_in"))
COMMANDS["mic"] = _Cmd("mic", "sound", "Play the Codec Zero microphone", "on|off", lambda c, a: _codec_input(c, a, "mic"))


# radio
@_cmd("radio_play", "radio", "Listen to the FM tuner (optionally at a frequency)", "[MHz]")
def _radio_play(ctx: _Ctx, a: dict):
    v = a.get("value") or a.get("frequency")
    ctx.call("POST", "/api/radio/play", {"frequency_khz": _freq_khz(v) if v not in (None, "") else None})


@_cmd("radio_tune", "radio", "Tune the FM tuner", "MHz")
def _radio_tune(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/radio/tune", {"frequency_khz": _freq_khz(_value(a, "frequency"))})


@_cmd("radio_seek", "radio", "Seek to the next station up or down", "up|down")
def _radio_seek(ctx: _Ctx, a: dict):
    d = str(a.get("value") or "up").lower()
    ctx.call("POST", "/api/radio/seek", {"up": d not in ("down", "false", "0", "-")})


@_cmd("radio_mono", "radio", "FM mono on/off", "on|off")
def _radio_mono(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/radio/mono", {"enabled": _onoff(a)})


_simple("radio_stop", "radio", "Stop the tuner", "POST", "/api/radio/stop")
_simple("radio_scan", "radio", "Scan the band for stations", "POST", "/api/radio/scan")


@_cmd("fmtx", "radio", "FM transmitter on/off (the legal notice must be accepted in the UI first)", "on|off")
def _fmtx(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/fmtx/power", {"on": _onoff(a)})


# bluetooth
@_cmd("bt_power", "bluetooth", "Bluetooth on/off", "on|off|toggle")
def _bt_power(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/bt/power", {"on": _onoff(a, ctx.state()["bt_enabled"])})


@_cmd("bt_connect", "bluetooth", "Connect a paired speaker (none = the best one)", "[mac]")
def _bt_connect(ctx: _Ctx, a: dict):
    mac = a.get("value") or a.get("mac")
    ctx.call("POST", "/api/bt/connect", {"mac": str(mac).upper()} if mac else {})


@_cmd("bt_codec", "bluetooth", "Bluetooth codec (SBC, SBC-XQ, AAC, aptX, aptX-HD, LDAC)", "codec")
def _bt_codec(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/bt/codec", {"codec": str(_value(a, "codec"))})


@_cmd("bt_primary", "bluetooth", "Make a paired speaker the main one", "mac")
def _bt_primary(ctx: _Ctx, a: dict):
    ctx.call("POST", "/api/bt/primary", {"mac": str(_value(a, "mac")).upper()})


# recording
@_cmd("record", "recording", "Record what plays (live sources)", "on|off|toggle")
def _record(ctx: _Ctx, a: dict):
    on = _onoff(a, ctx.state()["recording"], default=True)
    ctx.call("POST", "/api/recordings/start" if on else "/api/recordings/stop")


# query
_QUERIES = {
    "status": None,
    "streams": "/api/streams",
    "favorites": "/api/streams?favorites=true",
    "links": "/api/links",
    "playlists": "/api/links",
    "recordings": "/api/recordings",
    "bt_devices": "/api/bt/devices",
    "eq": "/api/eq",
    "eq_presets": "/api/eq/presets",
    "outputs": "/api/outputs",
    "codec": "/api/codec",
    "usb_audio": "/api/usb-audio",
    "hdmi": "/api/hdmi",
    "radio": "/api/radio",
    "network": "/api/network/status",
}


@_cmd("get", "query", "Publish a list or settings on <base>/data/<what>: " + ", ".join(_QUERIES), "what")
def _get(ctx: _Ctx, a: dict):
    what = str(_value(a, "what")).strip().lower()
    if what not in _QUERIES:
        raise MqttError("get: " + ", ".join(_QUERIES))
    if what == "status":
        data = ctx.state()
    else:
        data = ctx.call("GET", _QUERIES[what])
        if what == "links" and isinstance(data, dict):
            data = data.get("links") or []
        elif what == "playlists" and isinstance(data, dict):
            data = data.get("playlists") or []
        if what in ("streams", "favorites") and isinstance(data, list):
            data = [{k: x.get(k) for k in ("id", "name", "genre", "category", "favorite")} for x in data]
    ctx.publish_data(what, data)
    return f"{ctx.b.base(ctx.s)}/data/{what}"


# system
_simple("reboot", "system", "Reboot SAFYDO", "POST", "/api/system/reboot")
_simple("shutdown", "system", "Shut SAFYDO down safely", "POST", "/api/system/shutdown")


@_cmd("api", "api", "Call any endpoint: method, path, body (JSON)", '{"method","path","body"}')
def _api(ctx: _Ctx, a: dict):
    method = str(a.get("method") or "GET").upper()
    path = str(_value(a, "path"))
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise MqttError("method: GET POST PUT PATCH DELETE")
    parts = urllib.parse.urlsplit(path)
    clean = parts.path
    # Checked as the server will route it, and only the checked form is sent:
    # no percent-escapes (/api/%6dqtt), backslashes, empty or dot segments.
    if (
        parts.scheme or parts.netloc
        or not _API_PATH_RE.match(clean)
        or "//" in clean
        or any(seg in (".", "..") for seg in clean.split("/"))
        or clean.lower().startswith(("/api/mqtt", "/api/auth", "/api/backup", "/api/update"))
    ):
        raise MqttError("path: /api/..., not the MQTT, login or backup settings")
    query = urllib.parse.urlencode(urllib.parse.parse_qsl(parts.query))
    target = clean + (f"?{query}" if query else "")
    data = ctx.call(method, target, a.get("body") if method != "GET" else None)
    if data is not None and method == "GET":
        ctx.publish_data("api", data)
        return f"{ctx.b.base(ctx.s)}/data/api"
    return None
