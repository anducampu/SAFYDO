"""FastAPI backend — Phase 3."""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import threading
import time
import urllib.parse
from typing import Any, Callable, List, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, PlainTextResponse
from pydantic import BaseModel, Field

from backend.textsafe import SafeJSONResponse
from backend.config import INSTALL_DIR, cfg_get, cfg_set, get_file_playlists, get_links, get_player, get_radio
from backend.services.file_playlists import FilePlaylistError
from backend.services.links import PLATFORM_LABELS, LinkError, ytdl_path
from backend.services import station_lookup, stream_info, stream_settings
from backend.services.radio import RadioService
from backend.services.mpv import MpvError
from backend.services.bt_guard import BtGuard
from backend.services.xq_probe import XqProbe
from backend.services.bluetooth import (
    list_devices,
    pair_device,
    remove_device,
    scan_devices,
    select_codec,
    set_primary,
    start_scan,
    watchdog_info,
)
from backend.services import files as files_svc
from backend.services import sources as sources_svc
from backend.services.leds import BlinktLeds, driver_usable, radio_overlay_configured
from backend.services.network import (
    add_wifi,
    captive_start,
    captive_stop,
    forget_wifi,
    read_network_status,
    scan_wifi,
)
from backend.services.system import (
    bt_connect,
    full_status,
    read_bt_status,
    refresh_bt_status,
    set_bt_reconnect_hook,
)

_ws_clients: set[WebSocket] = set()
_status_task: asyncio.Task | None = None
_viz_task: asyncio.Task | None = None
_viz_clients_active = False

# Blinkt LED VU meter (physical mirror of the on-screen meter).
_leds: BlinktLeds | None = None
_leds_enabled = False
_leds_brightness = 0.5
_led_stop = threading.Event()


def _led_worker() -> None:
    # Read the (delayed) VU levels and drive the LEDs at ~30 Hz while enabled.
    # No mpv IPC here — the analyzer tap is kept alive/ticked by _viz_loop.
    # The Blinkt driver is created here: lgpio requires the handle to be opened
    # and used on the same thread. It exists only while the LEDs are on, because
    # claiming the pins and blanking the strip clocks GPIO 23, which is the
    # tuner's reset line on a board fitted with a DABBoard. A driver that failed
    # stays put until the switch goes off, so it isn't retried four times a second.
    global _leds
    while not _led_stop.is_set():
        if _leds_enabled:
            if _leds is None:
                _leds = BlinktLeds()
            if _leds.available:
                try:
                    _leds.render(get_player().spectrum.levels(), _leds_brightness)
                except Exception:
                    pass
                time.sleep(0.033)
                continue
        elif _leds is not None:
            _leds.close()
            _leds = None
        time.sleep(0.25)
    if _leds is not None:
        _leds.close()
        _leds = None


def _leds_fitted() -> bool:
    # An APA102 strip can't be detected, so the owner says. Unset, the header
    # probe decides: GPIO 23 may be the tuner's reset, and one stray tap on the LED
    # switch would clock it, so only an empty header (no tuner answered) says yes.
    value = str(cfg_get("leds.fitted")).lower()
    if value in ("true", "1", "yes"):
        return True
    if value in ("false", "0", "no"):
        return False
    if not RadioService.board_supported():
        return True
    return get_radio().fitted is False


_gpio_boards = None


def _gpio():
    global _gpio_boards
    if _gpio_boards is None:
        from backend.services.gpio_boards import GpioBoards

        _gpio_boards = GpioBoards(get_radio(), _radio_active, lambda: _leds_enabled, _fmtx_on)
    return _gpio_boards


def _fmtx_on() -> bool:
    from backend.services.fmtx import FmTx

    return FmTx.on()


_fmtx_svc = None


def _fmtx():
    global _fmtx_svc
    if _fmtx_svc is None:
        from backend.services.fmtx import FmTx

        _fmtx_svc = FmTx(cfg_get, cfg_set, _fmtx_now_playing, _fmtx_restart_output)
    return _fmtx_svc


_codec_svc = None


def _codec():
    """The Codec Zero service (docs/codec-zero.md), also hung on the player so
    any other source ends a live input."""
    global _codec_svc
    if _codec_svc is None:
        from backend.services.codec_zero import CodecZero

        player = get_player()
        _codec_svc = CodecZero(player, cfg_get, cfg_set, lambda: _outputs().output_changed())
        player.codec = _codec_svc
    return _codec_svc


_usb_audio_svc = None


def _usb_audio():
    """The USB sound card service (docs/usb-audio.md)."""
    global _usb_audio_svc
    if _usb_audio_svc is None:
        from backend.services.usb_audio import UsbAudio

        _usb_audio_svc = UsbAudio(cfg_get, cfg_set, lambda: _outputs().output_changed())
    return _usb_audio_svc


_outputs_svc = None


def _outputs():
    """Every output at once: levels, balance, route (backend/services/outputs.py)."""
    global _outputs_svc
    if _outputs_svc is None:
        from backend.services.outputs import Outputs

        _outputs_svc = Outputs(get_player(), _codec(), _usb_audio(), cfg_get, cfg_set)
        get_player().on_main_volume = lambda: _outputs_svc.apply_main(force=True)
    return _outputs_svc


_codec_leds_svc = None


def _codec_leds():
    """The Codec Zero's green (line out) and red (speaker) LEDs."""
    global _codec_leds_svc
    if _codec_leds_svc is None:
        from backend.services.codec_leds import CodecLeds

        _codec_leds_svc = CodecLeds(_codec(), cfg_get, lambda: _leds_enabled, _button_action)
    return _codec_leds_svc


def _step_station(forward: bool, favorites: bool) -> None:
    """The next (or previous) station in the list, after the one playing."""
    player = get_player()
    streams = player.list_streams(favorites_only=favorites)
    if not streams:
        return
    saved = player.saved_state()
    meta = saved.get("meta") or {}
    current = -1
    if saved.get("source") == "stream":
        for i, st in enumerate(streams):
            if (meta.get("id") and st.get("id") == meta.get("id")) or st.get("url") == saved.get("url"):
                current = i
                break
    if current < 0:
        nxt = 0 if forward else len(streams) - 1
    else:
        nxt = (current + (1 if forward else -1)) % len(streams)
    player.play_stream(streams[nxt]["id"])


def _button_action(action: str) -> None:
    """What the Codec Zero's button does (codec_zero.button_*); runs on its own
    thread, from codec_leds.py."""
    from backend.services.bluetooth import switched_off
    from backend.services.scripts import run_script

    player = get_player()
    codec = _codec()
    print(f"codec button: {action}", flush=True)
    try:
        if action == "play_pause":
            if player.mpv.available() and not player.mpv.get_property_safe("idle-active", True):
                player.toggle_pause()
            else:
                player.resume_last()
        elif action in ("next_station", "prev_station", "next_favorite"):
            _step_station(action != "prev_station", action == "next_favorite")
        elif action == "mute":
            player.set_mute(not player.muted)
        elif action in ("volume_up", "volume_down"):
            now = int(player._volume_config() or 0)
            player.set_volume(max(0, min(100, now + (5 if action == "volume_up" else -5))))
        elif action == "bluetooth":
            run_script("bt_power.sh", "on" if switched_off() else "off", timeout=60)
        elif action == "together":
            _outputs().update({"together": not _outputs().settings()["together"]})
        elif action in ("line_out", "speaker", "leds"):
            codec.update({action: not codec.settings()[action]})
        elif action in ("line_in", "mic"):
            if codec.listening == action:
                codec.stop()
                codec.update({action: False})
            else:
                codec.update({action: True})
                codec.play(action)
        elif action == "shutdown":
            script = INSTALL_DIR / "scripts" / "safe_shutdown.sh"
            if script.is_file():
                subprocess.Popen([str(script)], start_new_session=True)
    except Exception as exc:  # noqa: BLE001 - a button must never take the backend down
        print(f"codec button {action}: {exc}", flush=True)


_mqtt_svc = None


def _mqtt():
    """MQTT control (backend/services/mqtt_bridge.py), off until switched on."""
    global _mqtt_svc
    if _mqtt_svc is None:
        from pathlib import Path

        from backend.services.mqtt_bridge import MqttBridge

        _mqtt_svc = MqttBridge(
            Path(cfg_get("paths.state_dir") or "/var/lib/audio-player"),
            lambda: full_status(get_player(), deep_check=False),
            _mqtt_local,
        )
    return _mqtt_svc


def _codec_input_level() -> dict | None:
    """The live input's meter for the WS frames; None unless a Codec Zero
    input plays (one stat, no subprocess: this runs 20 times a second)."""
    svc = _codec_svc
    if svc is None or svc.listening is None:
        return None
    try:
        return svc.input_level()
    except Exception:  # noqa: BLE001 - a meter must never break the stream
        return None


def _mqtt_local(action: str, args: dict) -> None:
    """MQTT commands with no endpoint of their own. Unlike _button_action, a
    failure is raised, so it reaches <base>/result."""
    player = get_player()
    if action == "play_pause":
        if player.mpv.available() and not player.mpv.get_property_safe("idle-active", True):
            player.toggle_pause()
        else:
            player.resume_last()
    elif action in ("next_station", "prev_station", "next_favorite", "prev_favorite"):
        _step_station(action.startswith("next"), action.endswith("favorite"))
    else:
        raise ValueError(f"unknown local action {action}")


def _fmtx_now_playing() -> str:
    """RadioText: "Station: Title" for a stream, the title for anything else."""
    player = get_player()
    mpv = player.mpv
    if not mpv.available() or mpv.get_property_safe("idle-active", True):
        return ""
    info = mpv.track_info()
    name = str((player.saved_state().get("meta") or {}).get("name") or info.get("station") or "")
    title = str(info.get("title") or "")
    if title and name and title != name:
        return f"{name}: {title}"
    return title or name


def _fmtx_restart_output() -> None:
    """mpv's output changes with FM TX (mpv_daemon.sh picks it at start): restart
    it and carry on with what was playing."""
    from backend.services.audio_verify import restart_mpv_service

    player = get_player()
    mpv = player.mpv
    playing = mpv.available() and not mpv.get_property_safe("idle-active", True) and not mpv.get_property_safe("pause", True)
    live_input = _codec_svc.listening if _codec_svc is not None else None
    if restart_mpv_service(mpv) and playing:
        try:
            if live_input:
                _codec_svc.play(live_input)  # the capture, back on the new output
                return
            player.resume_last()
        except Exception as exc:  # noqa: BLE001 — the switch itself worked
            print(f"fmtx: resume after the output change failed: {exc}", flush=True)


def _radio_active() -> bool:
    # Either signal is enough: the setting is what was asked for, the overlay is
    # what the board will actually boot with.
    wanted = str(cfg_get("radio.enabled") or "false").lower() in ("true", "1", "yes")
    return wanted or radio_overlay_configured()


def _dump(model: BaseModel) -> dict:
    # Pydantic v1 (Debian Bookworm ships 1.10) uses .dict(); v2 uses .model_dump().
    return model.model_dump() if hasattr(model, "model_dump") else model.dict()


def require_token(x_safydo_token: str | None = Header(default=None, alias="X-Safydo-Token")) -> None:
    expected = os.environ.get("PLAYER_API_TOKEN", "")
    if expected and x_safydo_token != expected:
        raise HTTPException(status_code=401, detail="unauthorized")


async def _viz_loop() -> None:
    # Manage the analyzer tap as WS clients come and go: attach on the first
    # client, detach on the last, and periodically re-attach if it was lost.
    # The 20 Hz level ticking lives in _broadcast_status (the loop that actually
    # sends the frames) so levels stay fresh even if an mpv IPC call here stalls.
    global _viz_clients_active
    ensure_ticks = 0
    while True:
        # LEDs need the tap too, even with no web client watching.
        leds_only = _leds_enabled and not _ws_clients
        active = bool(_ws_clients) or _leds_enabled
        player = get_player()
        # Guarded: an mpv IPC timeout (busy load, FIFO stall) raises OSError,
        # and an escaping one ended this task for good — no tap re-attached,
        # no LED ticks — until the backend restarted.
        try:
            if active != _viz_clients_active:
                _viz_clients_active = active
                ensure_ticks = 0
                await asyncio.to_thread(player.set_viz_active, active)
            elif active:
                ensure_ticks += 1
                if ensure_ticks >= 10:  # ~ every 5 s (0.5 s poll) — cheap re-check
                    ensure_ticks = 0
                    await asyncio.to_thread(player.ensure_viz_filters)
        except Exception as exc:  # noqa: BLE001
            print(f"viz loop: {type(exc).__name__}: {exc}", flush=True)
        if leds_only:
            # No _broadcast_status running (no web client) — tick the analyzer
            # here at 20 Hz so the LED meter still gets fresh levels.
            await asyncio.to_thread(player.spectrum.tick, analyze=True)
            await asyncio.sleep(0.05)
        else:
            await asyncio.sleep(0.5)


async def _bt_watch_loop() -> None:
    """Notice a speaker that reconnects by itself (switched back on) while no
    page is open: the check behind the resume hook runs inside read_bt_status,
    which only the status readers (WebSocket, MQTT, REST) used to call. With
    nobody watching, playback never came back. It is a D-Bus property read and
    a small file read, throttled inside to every 15 s."""
    while True:
        await asyncio.sleep(15)
        if _ws_clients:
            continue  # the 1 Hz status already reads it
        try:
            await asyncio.to_thread(read_bt_status)
        except Exception as exc:  # noqa: BLE001 - keep watching
            print(f"bt watch: {type(exc).__name__}: {exc}", flush=True)


async def _ensure_viz_for_clients() -> None:
    if not _ws_clients:
        return
    await asyncio.to_thread(get_player().set_viz_active, True)


async def _broadcast_status() -> None:
    # Two cadences on one socket: tiny spectrum-only frames at 20 Hz keep the VU
    # meter fluid; the heavyweight full status goes out once a second. This loop
    # also *ticks* the analyzer each iteration (a cheap tmpfs read) so the level
    # it sends is always freshly computed — no reliance on a separate ticker.
    FULL_EVERY = 20
    frame = 0
    last_key: object = None
    last_sent = 0.0
    while _ws_clients:
        player = get_player()
        bands = await asyncio.to_thread(player.spectrum.tick, analyze=True)
        if frame % FULL_EVERY == 0:

            def _status_with_spectrum() -> dict:
                body = full_status(player, deep_check=False)
                # bands is [left, right] channel levels (stereo VU meter).
                body["spectrum"] = {"bands": bands, "active": True, "input": _codec_input_level()}
                return body

            try:
                body = await asyncio.to_thread(_status_with_spectrum)
            except Exception as exc:  # noqa: BLE001 — one bad read mustn't end the stream
                print(f"status broadcast: {type(exc).__name__}: {exc}", flush=True)
                body = {"type": "spectrum", "bands": bands, "input": _codec_input_level()}
        else:
            body = {"type": "spectrum", "bands": bands, "input": _codec_input_level()}
        full = frame % FULL_EVERY == 0
        frame += 1
        if not _ws_clients:
            break
        if not full:
            # Silence or pause: the same levels 20 times a second. Send a
            # repeat at most every 0.5 s (the meter's hold needs a heartbeat).
            key = (bands, body.get("input"))
            now = time.monotonic()
            if key == last_key and now - last_sent < 0.5:
                await asyncio.sleep(0.05)
                continue
            last_key, last_sent = key, now
        payload = json.dumps(body, separators=(",", ":"))
        clients = list(_ws_clients)
        # Concurrently, each with a deadline: one phone that dropped off WiFi
        # without closing its socket must not freeze every other client (and
        # the LED meter, which only ticks itself when no client is left).
        results = await asyncio.gather(
            *(asyncio.wait_for(ws.send_text(payload), 1.0) for ws in clients), return_exceptions=True
        )
        for ws, res in zip(clients, results):
            if isinstance(res, BaseException):
                _ws_clients.discard(ws)
                if isinstance(res, asyncio.TimeoutError):
                    try:
                        await asyncio.wait_for(ws.close(), 0.5)
                    except BaseException:  # noqa: BLE001
                        pass
        await asyncio.sleep(0.05)


def _flag(key: str, default: bool) -> bool:
    # Not `cfg_get(key) or default`: a saved false is falsy, and that spelling
    # silently turned audio.resume_on_boot: false back into true.
    value = cfg_get(key)
    if value is None or value == "":
        return default
    return str(value).lower() in ("true", "1", "yes")


def _mpv_idle() -> bool | None:
    """None: no mpv to ask. Blocking IPC (up to the client's 8 s timeout), so
    callers run it in a thread — on the event loop a busy mpv froze every
    request and the status stream with it."""
    mpv = get_player().mpv
    if not mpv.available():
        return None
    return bool(mpv.get_property_safe("idle-active", True))


async def _resume_on_boot() -> None:
    player = get_player()
    if player.saved_state().get("source") == "radio":
        get_radio().resume_after_boot()
        return
    if not _flag("audio.resume_on_boot", True):
        return
    for _ in range(45):
        await asyncio.sleep(2)
        try:
            idle = await asyncio.to_thread(_mpv_idle)
            if idle is None:
                continue
            if idle:
                await asyncio.to_thread(player.resume_last)
            return
        except (MpvError, OSError, ValueError, json.JSONDecodeError):
            continue


async def _resume_if_idle(wait_mpv: float = 0.0) -> bool:
    """Restart the last stream/track after a BT reconnect or codec switch
    interrupted mpv (an ALSA write error drops mpv back to idle).

    wait_mpv: seconds to wait for the mpv socket, for flows that just
    restarted audio-player-mpv.service (e.g. set_primary)."""
    try:
        waited = 0.0
        while (idle := await asyncio.to_thread(_mpv_idle)) is None:
            if waited >= wait_mpv:
                return False
            await asyncio.sleep(1)
            waited += 1
        if not idle:
            return False
        result = await asyncio.to_thread(get_player().resume_last)
        return result is not None
    except (MpvError, OSError, ValueError, json.JSONDecodeError):
        return False


def _same_origin(scope: dict) -> bool:
    """True unless a browser sent this on behalf of another site.

    Sec-Fetch-Site is the browser's own verdict; older browsers only send
    Origin, compared with the Host nginx passes on. No header at all is not a
    browser (curl from the shell scripts, the TUI), which CSRF cannot reach.
    """
    headers = {k.decode("latin-1"): v.decode("latin-1") for k, v in scope.get("headers") or []}
    site = headers.get("sec-fetch-site")
    if site:
        return site in ("same-origin", "none")
    origin = headers.get("origin")
    if not origin:
        return True
    try:
        origin_host = urllib.parse.urlsplit(origin).hostname
        host = urllib.parse.urlsplit("//" + headers.get("host", "")).hostname
    except ValueError:
        return False
    return bool(origin_host) and origin_host == host


class _SameOriginOnly:
    """Refuses cross-site writes and WebSockets.

    Dropping CORS only stops another site *reading* the answers. A POST without
    a body (shutdown, reboot, captive/start, recordings/start, transport/*) is a
    "simple" request — no preflight — so any page a LAN user opened could still
    fire it with mode: "no-cors", and open /ws/status to read the full status.
    """

    SAFE = frozenset({"GET", "HEAD", "OPTIONS"})

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        kind = scope["type"]
        guarded = kind == "websocket" or (kind == "http" and scope["method"] not in self.SAFE)
        if guarded and not _same_origin(scope):
            if kind == "websocket":
                await receive()  # websocket.connect
                await send({"type": "websocket.close", "code": 1008})
                return
            body = b'{"detail":"cross-site request refused"}'
            await send(
                {
                    "type": "http.response.start",
                    "status": 403,
                    "headers": [
                        (b"content-type", b"application/json"),
                        (b"content-length", str(len(body)).encode()),
                    ],
                }
            )
            await send({"type": "http.response.body", "body": body})
            return
        await self.app(scope, receive, send)


# SafeJSONResponse: a file name holding raw bytes must not turn a listing into a 500.
app = FastAPI(title="RPI Audio Player", version="0.3.0", default_response_class=SafeJSONResponse)
# No CORS middleware on purpose: the UI is served same-origin by nginx (and the
# Vite dev server proxies /api), so nothing legitimate is cross-origin. With
# allow_origins=["*"] any page a LAN user opened could drive this root backend
# and read the answers, e.g. make /api/streams/probe fetch LAN pages for it.
# Not reading is not enough: _SameOriginOnly stops it sending, too.
app.add_middleware(_SameOriginOnly)

_resume_task: asyncio.Task | None = None


# NOTE: FastAPI 0.92 (Debian Bookworm) predates the `lifespan=` parameter — it
# silently ignores it — so use the on_event handlers, which this version does
# support. (Passing lifespan= here ran the default no-op lifespan, so none of
# this startup code executed.)
@app.on_event("startup")
async def _on_startup() -> None:
    global _status_task, _viz_task, _resume_task, _leds_enabled, _leds_brightness
    try:
        await asyncio.to_thread(get_player().recorder.startup)
    except Exception:  # noqa: BLE001 — never block startup over leftovers
        pass
    # Device-initiated reconnects (speaker powered back on) resume playback.
    loop = asyncio.get_running_loop()

    def _on_bt_reconnected() -> None:
        asyncio.run_coroutine_threadsafe(_resume_if_idle(wait_mpv=8), loop)

    set_bt_reconnect_hook(_on_bt_reconnected)

    # Remount configured network drives (SMB/NFS) after a reboot — in the
    # background: awaited here, every unreachable NAS held the whole server
    # (UI and API) behind a mount timeout of up to 30 s.
    def _remount() -> None:
        try:
            files_svc.remount_all()
        except Exception:  # noqa: BLE001 — a flaky NAS must not matter
            pass

    threading.Thread(target=_remount, daemon=True, name="nas-remount").start()
    # Scan the header before anything claims a pin (the LED worker below): ~10 ms,
    # up to ~1 s with a Si4705 (its identify). A tuner the box is set up for is
    # asked too, and switched off (block removed) when it no longer answers, so
    # the LEDs / FM TX below can be offered again.
    try:
        _gpio().scan()
    except Exception:  # noqa: BLE001 — a failed scan only hides the hints
        pass
    # Blinkt LED VU meter — load saved state; the worker thread creates the
    # driver itself (lgpio handle must be opened on the thread that uses it).
    # The tuner wins over a saved "on": the tap and the worker stay idle, and the
    # saved value is left alone.
    # FM TX back on the air after a reboot only if the user set on_boot, and only
    # on an empty header. It turns the Blinkt off (one GPIO feature at a time).
    fmtx_boot = False
    try:
        from backend.services.fmtx import FmTx

        fmtx_boot = FmTx.on() or (
            _fmtx().settings()["on_boot"] and _fmtx().installed() and not _gpio().refusal("fmtx")
        )
    except Exception:  # noqa: BLE001
        pass
    _leds_enabled = (
        str(cfg_get("leds.enabled") or "false").lower() in ("true", "1", "yes")
        and not fmtx_boot
        and not _radio_active()
        and _leds_fitted()
        # A board found on the header wins over a saved "on": its pins may be
        # the Blinkt's (the DABBoard's reset is GPIO 23).
        and not _gpio().detected()
    )
    try:
        _leds_brightness = max(0.01, min(1.0, float(cfg_get("leds.brightness") or 0.5)))
    except (TypeError, ValueError):
        _leds_brightness = 0.5
    threading.Thread(target=_led_worker, daemon=True, name="blinkt-vu").start()
    if fmtx_boot:
        threading.Thread(target=_fmtx().boot, daemon=True, name="fmtx-boot").start()
    # Codec Zero: its mixer is set from the saved switches at every start.
    try:
        threading.Thread(target=_codec().boot, daemon=True, name="codec-zero-boot").start()
    except Exception as exc:  # noqa: BLE001
        print(f"codec zero: {exc}", flush=True)
    # Outputs: the route watcher (speaker comes or goes next to a wired output)
    # and the speaker's balance on every new transport.
    try:
        _outputs().start()
    except Exception as exc:  # noqa: BLE001
        print(f"outputs: {exc}", flush=True)
    try:
        _codec_leds().start()
    except Exception as exc:  # noqa: BLE001
        print(f"codec leds: {exc}", flush=True)
    get_radio().start_worker()
    guard = BtGuard()
    guard.start()
    XqProbe(
        get_player().mpv,
        on_reconnected=_on_bt_reconnected,
        controller_ok=guard.controller_ok,
    ).start()
    _resume_task = asyncio.create_task(_resume_on_boot())
    _viz_task = asyncio.create_task(_viz_loop())
    asyncio.create_task(_bt_watch_loop())
    try:
        _mqtt().start()  # returns at once; connects on its own thread
    except Exception as exc:  # noqa: BLE001 — MQTT must never block the player
        print(f"mqtt: {exc}", flush=True)


@app.on_event("shutdown")
async def _on_shutdown() -> None:
    if _resume_task is not None:
        _resume_task.cancel()
    if _viz_task and not _viz_task.done():
        _viz_task.cancel()
    if _status_task and not _status_task.done():
        _status_task.cancel()
    _led_stop.set()  # blank the LEDs (worker owns the lgpio handle)
    if _mqtt_svc is not None:
        await asyncio.to_thread(_mqtt_svc.stop)  # "offline" on the broker, not the last will
    get_radio().stop_worker()  # leaves the chip and capture running on purpose


class PlayUrlBody(BaseModel):
    url: str
    name: str | None = None
    genre: str | None = None
    # False for a finite file (a Jamendo track): full seek bar, no recording.
    # None keeps the old default — an arbitrary URL is treated as radio.
    live: bool | None = None


class LinkBody(BaseModel):
    url: str


class PlaylistCreateBody(BaseModel):
    name: str = ""


class PlaylistUpdateBody(BaseModel):
    name: str | None = None
    link_ids: list[str] | None = None
    shuffle: bool | None = None
    loop: bool | None = None


class StreamSettingsBody(BaseModel):
    retries: int | None = None
    reconnect_delay_max: int | None = None
    cache_secs: int | None = None
    rebuffer_secs: float | None = None
    prebuffer_on_start: bool | None = None
    timeout_secs: int | None = None
    user_agent: str | None = None
    output_buffer: float | None = None
    reset: bool = False


class CookiesBody(BaseModel):
    content: str = ""


class SeekBody(BaseModel):
    position: float = 0.0


class PlayFileBody(BaseModel):
    path: str


class PlayFolderBody(BaseModel):
    source: str = "usb"
    path: str = ""
    recursive: bool = False
    shuffle: bool = False
    loop: bool = False
    start_path: str | None = None


class QueueModesBody(BaseModel):
    shuffle: bool | None = None
    loop: bool | None = None


class FilePlaylistCreateBody(BaseModel):
    name: str = ""
    paths: list[str] = []


class FilePlaylistAddBody(BaseModel):
    paths: list[str] = []


class FilePlaylistUpdateBody(BaseModel):
    name: str | None = None
    paths: list[str] | None = None
    shuffle: bool | None = None
    loop: bool | None = None


class VolumeBody(BaseModel):
    level: int = Field(ge=0, le=100)


class VolumeFollowBody(BaseModel):
    enabled: bool


class EqBody(BaseModel):
    enabled: bool


class EqBandsBody(BaseModel):
    bands: list[float]


class NetworkDriveBody(BaseModel):
    type: str
    host: str
    share: str
    label: str = ""
    username: str = ""
    password: str = ""
    domain: str = ""
    options: str = ""


class StreamBody(BaseModel):
    name: str
    url: str
    genre: str = ""
    category: str = "Radio"
    favorite: bool = False
    homepage: str = ""


class ProbeBody(BaseModel):
    input: str


class FavoriteBody(BaseModel):
    favorite: bool


class LogoFindBody(BaseModel):
    # Overrides for a row edited but not saved yet; the saved station otherwise.
    url: str | None = None
    name: str | None = None
    homepage: str | None = None
    hint: str | None = None
    # The user pasted [hint] as the logo: use that image or report failure.
    only_hint: bool = False


class LogoBatchBody(BaseModel):
    only_missing: bool = True


class StreamPatchBody(BaseModel):
    name: str | None = None
    url: str | None = None
    homepage: str | None = None
    disabled: bool | None = None
    favorite: bool | None = None


class StreamsBody(BaseModel):
    streams: list[dict]


# Panels that can be switched off in Settings -> General. Neither keeps a
# process running while idle, so "off" mostly declutters the UI; Web links
# also stops its weekly yt-dlp upgrade timer.
MODULES = ("links", "files", "recordings")
# Source panels the user can put in any order (Settings -> General -> Panel order).
PANELS = ("radio", "stations", "links", "files")


def _panel_order(value: Any = None) -> list[str]:
    """A full, valid order: known names first as given (duplicates dropped),
    then any missing ones in the default order."""
    if value is None:
        value = cfg_get("ui.panel_order") or ""
    items = value.split(",") if isinstance(value, str) else list(value or [])
    order = [p for p in dict.fromkeys(str(x).strip() for x in items) if p in PANELS]
    return order + [p for p in PANELS if p not in order]


class ConfigBody(BaseModel):
    resume_on_boot: bool | None = None
    autoconnect_strategy: str | None = None
    wedge_reboot: bool | None = None
    leds_enabled: bool | None = None
    leds_brightness: float | None = None
    leds_fitted: bool | None = None
    radio_enabled: bool | None = None
    radio_resume_on_boot: bool | None = None
    radio_rds_region: str | None = None
    source_enabled: dict[str, bool] | None = None
    jamendo_client_id: str | None = None
    rewind_minutes: int | None = None
    modules: dict[str, bool] | None = None
    panel_order: list[str] | None = None
    recording: dict[str, Any] | None = None


class RadioPlayBody(BaseModel):
    frequency_khz: int | None = None


class RadioTuneBody(BaseModel):
    frequency_khz: int


class RadioSeekBody(BaseModel):
    up: bool = True


class RadioMonoBody(BaseModel):
    enabled: bool


class RadioPresetBody(BaseModel):
    name: str = ""
    frequency_khz: int


class BtConnectBody(BaseModel):
    mac: str | None = None


class BtMacBody(BaseModel):
    mac: str


class BtCodecBody(BaseModel):
    codec: str
    mac: str | None = None


class WifiBody(BaseModel):
    ssid: str
    password: str = ""


class EthernetBody(BaseModel):
    mode: str = "dhcp"
    address: Optional[str] = None
    prefix: Optional[int] = None
    gateway: Optional[str] = None
    dns: List[str] = []


def _handle_player_error(exc: Exception) -> None:
    if isinstance(exc, MpvError):
        raise HTTPException(status_code=503, detail=str(exc)) from exc
    if isinstance(exc, ValueError):
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if isinstance(exc, OSError):
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    raise exc


async def _run_player(fn: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
    try:
        return await asyncio.to_thread(fn, *args, **kwargs)
    except Exception as exc:
        _handle_player_error(exc)


@app.get("/health")
@app.get("/api/health")
async def health() -> dict[str, Any]:
    return {"status": "ok", "phase": 3}


@app.get("/api/status")
async def status(deep: bool = Query(default=True)) -> dict[str, Any]:
    # deep=0 is what the UI asks after an action: the WebSocket's 1 Hz frames
    # carry the light check anyway, and the deep one forks systemctl.
    return await asyncio.to_thread(full_status, get_player(), deep_check=deep)


@app.get("/api/streams")
async def list_streams(
    favorites: bool = Query(default=False), all: bool = Query(default=False)
) -> list[dict]:
    # all=True includes disabled stations (for the editor/backup); the browser
    # uses the default so disabled stations stay hidden from the play list.
    return get_player().list_streams(favorites_only=favorites, include_disabled=all)


@app.get("/api/bt/signal")
async def bt_signal() -> dict:
    """Live link quality/RSSI, read only on request: the Bluetooth panel polls
    this while it is open. Cached 5 s in link_signal(), so several open tabs
    still cost one HCI read pair per 5 s, and none when nobody is looking."""
    from backend.services.bluetooth import link_signal
    from backend.services.system import read_bt_status

    status = await asyncio.to_thread(read_bt_status)
    if not status.get("connected") or not status.get("mac"):
        return {"signal": None}
    return {"signal": await asyncio.to_thread(link_signal, status["mac"])}


@app.post("/api/streams/probe", dependencies=[Depends(require_token)])
async def probe_stream(body: ProbeBody) -> dict:
    """A website (afc.fm) or a stream URL → the playable streams found there."""
    return await asyncio.to_thread(station_lookup.probe, body.input)


@app.get("/api/streams/logos/batch")
async def logo_batch_status() -> dict:
    return station_lookup.logo_batch.status()


@app.post("/api/streams/logos/batch", dependencies=[Depends(require_token)])
async def logo_batch_start(body: LogoBatchBody) -> dict:
    return await asyncio.to_thread(station_lookup.logo_batch.start, get_player(), body.only_missing)


@app.get("/api/streams/check")
async def stream_check_status() -> dict:
    return station_lookup.health_check.status()


@app.post("/api/streams/check", dependencies=[Depends(require_token)])
async def stream_check_start() -> dict:
    return await asyncio.to_thread(station_lookup.health_check.start, get_player())


async def _scan_audio(stream_ids: list[str], wait: float = 8.0) -> None:
    """Reads codec, bitrate and sample rate of these stations and stores them.
    Waits at most [wait] seconds; a slow station is finished in the background."""
    if not stream_ids:
        return
    thread = stream_info.start_scan(get_player(), stream_ids)
    if wait > 0:
        await asyncio.to_thread(thread.join, wait)


@app.get("/api/streams/{stream_id}/alternatives", dependencies=[Depends(require_token)])
async def stream_alternatives(stream_id: str) -> list[dict]:
    stream = get_player().get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    return await asyncio.to_thread(station_lookup.alternatives, stream)


@app.patch("/api/streams/{stream_id}", dependencies=[Depends(require_token)])
async def patch_stream(stream_id: str, body: StreamPatchBody) -> dict:
    fields = {k: v for k, v in _dump(body).items() if v is not None}
    try:
        stream = await asyncio.to_thread(get_player().update_stream, stream_id, fields)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if not stream:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    if "url" in fields:
        station_lookup.health_check.forget(stream_id)
        if not stream.get("codec"):
            await _scan_audio([stream_id])
            stream = get_player().get_stream(stream_id) or stream
    return stream


@app.get("/api/logos/{name}")
async def logo_file(name: str) -> FileResponse:
    if not station_lookup.LOGO_NAME_RE.match(name):
        raise HTTPException(status_code=404, detail="no such logo")
    path = station_lookup.LOGO_DIR / name
    if not path.is_file():
        raise HTTPException(status_code=404, detail="no such logo")
    ext = name.rsplit(".", 1)[1]
    media = {"jpg": "image/jpeg", "ico": "image/x-icon", "svg": "image/svg+xml"}.get(ext, f"image/{ext}")
    # Content-addressed names: a new logo is a new URL, so cache for good.
    headers = {
        "Cache-Control": "public, max-age=31536000, immutable",
        "X-Content-Type-Options": "nosniff",
    }
    if ext == "svg":
        # Sanitised on the way in; this keeps it inert even if opened directly.
        headers["Content-Security-Policy"] = station_lookup.SVG_CSP
    return FileResponse(path, media_type=media, headers=headers)


@app.post("/api/streams/{stream_id}/logo/upload", dependencies=[Depends(require_token)])
async def upload_stream_logo(stream_id: str, request: Request) -> dict:
    """The request body is the image itself: PNG, JPEG, GIF, WebP, ICO or SVG
    (an uploaded or pasted file, or pasted SVG markup)."""
    player = get_player()
    if not player.get_stream(stream_id):
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    declared = request.headers.get("content-length")
    if declared and declared.isdigit() and int(declared) > station_lookup.MAX_IMAGE_BYTES:
        raise HTTPException(status_code=413, detail="image too large (3 MB at most)")
    data = b""
    async for chunk in request.stream():
        data += chunk
        if len(data) > station_lookup.MAX_IMAGE_BYTES:
            raise HTTPException(status_code=413, detail="image too large (3 MB at most)")
    found = await asyncio.to_thread(station_lookup.logo_from_bytes, data, allow_svg=True)
    if not found:
        raise HTTPException(
            status_code=400,
            detail="Not an image we can use: PNG, JPEG, GIF, WebP, ICO or SVG (no scripts, no external links)",
        )
    saved = await asyncio.to_thread(player.set_stream_logo, stream_id, found)
    return {"stream": saved, "found": True, "source": "upload"}


@app.post("/api/streams/{stream_id}/favorite", dependencies=[Depends(require_token)])
async def set_favorite(stream_id: str, body: FavoriteBody) -> dict:
    stream = await asyncio.to_thread(get_player().update_stream, stream_id, {"favorite": body.favorite})
    if not stream:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    return stream


@app.post("/api/streams/{stream_id}/logo", dependencies=[Depends(require_token)])
async def find_stream_logo(stream_id: str, body: LogoFindBody) -> dict:
    """Searches the web for this station's logo and stores the best one found."""
    player = get_player()
    stream = player.get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    found = await asyncio.to_thread(
        station_lookup.find_logo,
        (body.url or stream.get("url") or "").strip(),
        (body.name or stream.get("name") or "").strip(),
        (body.homepage or stream.get("homepage") or "").strip() or None,
        (body.hint or "").strip() or None,
        body.only_hint,
    )
    if not found:
        return {"stream": stream, "found": False}
    saved = await asyncio.to_thread(player.set_stream_logo, stream_id, found)
    return {"stream": saved or stream, "found": True, "source": found["source"]}


@app.delete("/api/streams/{stream_id}/logo", dependencies=[Depends(require_token)])
async def clear_stream_logo(stream_id: str) -> dict:
    saved = await asyncio.to_thread(get_player().set_stream_logo, stream_id, None)
    if not saved:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    return saved


@app.get("/api/streams/{stream_id}")
async def get_stream(stream_id: str) -> dict:
    stream = get_player().get_stream(stream_id)
    if not stream:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    return stream


@app.post("/api/streams", dependencies=[Depends(require_token)])
async def add_stream(body: StreamBody) -> dict:
    try:
        stream = await asyncio.to_thread(get_player().add_stream, _dump(body))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _scan_audio([stream["id"]])
    return get_player().get_stream(stream["id"]) or stream


@app.put("/api/streams", dependencies=[Depends(require_token)])
async def replace_streams(body: StreamsBody) -> list[dict]:
    player = get_player()
    before = {s.get("id"): s.get("url") for s in player.list_streams(include_disabled=True)}
    try:
        saved = await asyncio.to_thread(player.replace_streams, body.streams)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # New or re-addressed stations without audio details. A few are waited for,
    # so the editor's list comes back complete; a restored backup is not.
    todo = [s["id"] for s in saved if not s.get("codec") and before.get(s["id"]) != s["url"]]
    if not todo:
        return saved
    await _scan_audio(todo, wait=8.0 if len(todo) <= 3 else 0.0)
    return player.list_streams(include_disabled=True)


@app.delete("/api/streams/{stream_id}", dependencies=[Depends(require_token)])
async def delete_stream(stream_id: str) -> dict:
    ok = await asyncio.to_thread(get_player().delete_stream, stream_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"unknown stream: {stream_id}")
    station_lookup.health_check.forget(stream_id)
    return {"ok": True, "removed": stream_id}


@app.get("/api/sources")
async def sources_list() -> list[dict]:
    return await asyncio.to_thread(sources_svc.list_sources)


@app.get("/api/sources/{source_id}/genres")
async def sources_genres(source_id: str) -> list[str]:
    return await asyncio.to_thread(sources_svc.genres, source_id)


@app.get("/api/sources/{source_id}/browse")
async def sources_browse(
    source_id: str,
    genre: str | None = Query(default=None),
    q: str | None = Query(default=None),
    page: int = Query(default=0, ge=0),
) -> list[dict]:
    return await asyncio.to_thread(sources_svc.browse, source_id, genre, q, page)


@app.get("/api/config")
async def get_config() -> dict:
    def _read() -> dict:
        from datetime import datetime

        streams_path = INSTALL_DIR / "config" / "streams.json"
        version, count = None, 0
        try:
            version = datetime.fromtimestamp(streams_path.stat().st_mtime).strftime("%Y%m%d-%H%M%S")
            count = len(json.loads(streams_path.read_text()).get("streams") or [])
        except (OSError, json.JSONDecodeError):
            pass
        leds = _leds  # the worker can drop it between two reads
        return {
            "hostname": cfg_get("hostname") or "safydo",
            "mdns": cfg_get("mdns_name") or "safydo.local",
            "resume_on_boot": _flag("audio.resume_on_boot", True),
            "autoconnect_strategy": str(cfg_get("bluetooth.autoconnect_strategy") or "strongest"),
            "wedge_reboot": str(cfg_get("bluetooth.wedge_reboot") or "false").lower()
            in ("true", "1", "yes"),
            # yes|no|unknown — anything but "yes" means a wedged controller can
            # only be recovered by a reboot, which is what the switch above buys.
            "wedge_rebind_viable": watchdog_info().get("rebind_viable", "unknown"),
            "streams_version": version,
            "streams_count": count,
            "leds_enabled": _leds_enabled,
            "leds_brightness": _leds_brightness,
            # A strip can't be detected (APA102 is write-only), so with the LEDs
            # off this only says the driver can be tried. A failure shows up once
            # they're on.
            "leds_available": driver_usable(leds),
            "leds_error": leds.error if leds is not None else "",
            "leds_fitted": _leds_fitted(),
            "radio_enabled": _radio_active(),
            "radio_state": get_radio().state(),
            "radio_fitted": get_radio().fitted,
            "radio_tools": get_radio()._tools_present(),
            "radio_board": get_radio().board,
            "radio_chip": get_radio().chip_info,
            "gpio": _gpio().summary(),
            "radio_resume_on_boot": _flag("radio.resume_on_boot", False),
            "radio_rds_region": get_radio()._region(),
            "sources": sources_svc.list_sources(),
            "rewind_minutes": get_player().rewind_minutes(),
            "modules": {m: _flag(f"modules.{m}", True) for m in MODULES},
            "panel_order": _panel_order(),
            "recording": get_player().recorder.settings(),
            **get_player().rewind_info(),
        }

    return await asyncio.to_thread(_read)


@app.put("/api/config", dependencies=[Depends(require_token)])
async def put_config(body: ConfigBody) -> dict:
    global _leds_enabled, _leds_brightness

    # Checked before anything is written, and only when this request turns one of
    # them on: an unrelated setting mustn't start failing because of this rule.
    # One GPIO feature at a time (gpio_boards.refusal is the only judge).
    fitted_next = await asyncio.to_thread(_leds_fitted) if body.leds_fitted is None else body.leds_fitted
    if body.leds_enabled and not fitted_next:
        raise HTTPException(status_code=409, detail="Say the Blinkt strip is fitted first")
    radio_board = get_radio().board
    for wanted, feature in ((body.leds_enabled or body.leds_fitted, "blinkt"), (body.radio_enabled, radio_board)):
        if wanted:
            why = await asyncio.to_thread(_gpio().refusal, feature)
            if not why and feature == radio_board and fitted_next:
                why = "A Blinkt strip is marked as fitted. Remove it and turn that setting off first"
            if why:
                raise HTTPException(status_code=409, detail=why)
    if body.leds_enabled and body.radio_enabled:
        raise HTTPException(status_code=409, detail="Only one GPIO feature at a time")

    # Everything that can be refused is checked before the first write: a 400
    # after half the request was saved left the UI and the box disagreeing.
    if body.autoconnect_strategy is not None and body.autoconnect_strategy not in ("strongest", "primary"):
        raise HTTPException(status_code=400, detail="strategy must be 'strongest' or 'primary'")
    if body.radio_rds_region is not None and body.radio_rds_region not in ("E", "U"):
        raise HTTPException(status_code=400, detail="region must be E (RDS) or U (RBDS)")
    unknown_modules = [name for name in (body.modules or {}) if name not in MODULES]
    if unknown_modules:
        raise HTTPException(status_code=400, detail=f"unknown module: {unknown_modules[0]}")
    unknown_panels = [p for p in (body.panel_order or []) if p not in PANELS]
    if unknown_panels:
        raise HTTPException(status_code=400, detail=f"unknown panel: {unknown_panels[0]}")
    clean_recording: dict = {}
    if body.recording:
        from backend.services.recorder import RecorderError, validate as validate_recording

        try:
            clean_recording = validate_recording(body.recording)
        except RecorderError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _apply() -> None:
        if body.resume_on_boot is not None:
            cfg_set("audio.resume_on_boot", "true" if body.resume_on_boot else "false")
        if body.autoconnect_strategy is not None:
            cfg_set("bluetooth.autoconnect_strategy", body.autoconnect_strategy)
        if body.wedge_reboot is not None:
            cfg_set("bluetooth.wedge_reboot", "true" if body.wedge_reboot else "false")
        if body.radio_enabled is not None:
            get_radio().set_enabled(body.radio_enabled)
        if body.radio_resume_on_boot is not None:
            cfg_set("radio.resume_on_boot", "true" if body.radio_resume_on_boot else "false")
        if body.radio_rds_region is not None:
            get_radio().set_region(body.radio_rds_region)

    try:
        await asyncio.to_thread(_apply)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except OSError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc

    if body.leds_fitted is not None:
        await asyncio.to_thread(cfg_set, "leds.fitted", "true" if body.leds_fitted else "false")
        if not body.leds_fitted:
            _leds_enabled = False
            await asyncio.to_thread(cfg_set, "leds.enabled", "false")
    if body.leds_enabled is not None:
        _leds_enabled = body.leds_enabled
        await asyncio.to_thread(cfg_set, "leds.enabled", "true" if body.leds_enabled else "false")
    if body.leds_brightness is not None:
        _leds_brightness = max(0.01, min(1.0, body.leds_brightness))
        await asyncio.to_thread(cfg_set, "leds.brightness", str(round(_leds_brightness, 3)))

    if body.source_enabled:
        known = set(sources_svc.PROVIDERS.keys())

        def _set_sources() -> None:
            for sid, on in body.source_enabled.items():
                if sid in known:
                    cfg_set(f"sources.{sid}.enabled", "true" if on else "false")

        await asyncio.to_thread(_set_sources)
    if body.panel_order is not None:
        await asyncio.to_thread(cfg_set, "ui.panel_order", ",".join(_panel_order(body.panel_order)))
    if body.modules:
        for name, on in body.modules.items():
            await asyncio.to_thread(cfg_set, f"modules.{name}", "true" if on else "false")
            if name == "links":
                # Nothing of Web links runs while idle except the weekly yt-dlp
                # upgrade; off means that stops too.
                await asyncio.to_thread(
                    subprocess.run,
                    ["systemctl", "enable" if on else "disable", "--now", "audio-player-ytdlp-update.timer"],
                    capture_output=True,
                    timeout=30,
                )
    for key, value in clean_recording.items():
        await asyncio.to_thread(cfg_set, f"recording.{key}", str(value))
    if body.rewind_minutes is not None:
        minutes = max(0, min(120, int(body.rewind_minutes)))
        await asyncio.to_thread(cfg_set, "audio.rewind_minutes", str(minutes))
        # Re-size the buffer of whatever is playing now, not only the next one.
        await _run_player(get_player().apply_rewind)
    if body.jamendo_client_id is not None:
        await asyncio.to_thread(cfg_set, "sources.jamendo.client_id", body.jamendo_client_id.strip())

    return await get_config()


@app.post("/api/play/resume")
async def play_resume() -> dict:
    """Resume the saved source if mpv sits idle (install.sh calls this at the
    end of a deploy when something was playing before it began; the install
    restarts mpv after the backend's own resume-on-boot has already run).
    Waits up to 30 s for the mpv socket. A saved FM session is handed to the
    radio worker, which plays it once the speaker is ready."""
    if get_player().saved_state().get("source") == "radio":
        return {"resumed": get_radio().resume_interrupted(), "source": "radio"}
    resumed = await _resume_if_idle(wait_mpv=30)
    return {"resumed": resumed, "source": get_player().saved_state().get("source")}


@app.post("/api/play/stream/{stream_id}")
async def play_stream(stream_id: str) -> dict:
    result = await _run_player(get_player().play_stream, stream_id)
    await _ensure_viz_for_clients()
    return result


@app.post("/api/play/url")
async def play_url(body: PlayUrlBody) -> dict:
    meta = {"name": body.name, "genre": body.genre} if body.name else {}
    if body.live is not None:
        meta["is_live"] = body.live
    result = await _run_player(get_player().play_url, body.url, meta or None)
    await _ensure_viz_for_clients()
    return result


@app.get("/api/links")
async def list_links() -> dict:
    links = get_links()
    return {
        "ytdl": ytdl_path() is not None,
        "ytdl_version": await asyncio.to_thread(links.version),
        "platforms": PLATFORM_LABELS,
        "links": links.list(),
        "cookies": links.cookies_status(),
        "playlists": links.playlists(),
    }


@app.post("/api/links/playlists", dependencies=[Depends(require_token)])
async def create_link_playlist(body: PlaylistCreateBody) -> dict:
    try:
        return await asyncio.to_thread(get_links().create_playlist, body.name)
    except LinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


def _playing_playlist_id() -> str | None:
    return get_player().queue_playing("link_playlist")


@app.put("/api/links/playlists/{playlist_id}", dependencies=[Depends(require_token)])
async def update_link_playlist(playlist_id: str, body: PlaylistUpdateBody) -> dict:
    try:
        playlist = await asyncio.to_thread(
            get_links().update_playlist,
            playlist_id,
            name=body.name,
            link_ids=body.link_ids,
            shuffle=body.shuffle,
            loop=body.loop,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}") from exc
    except LinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    # Edits to the playlist that is playing apply to mpv's queue right away,
    # without interrupting the current entry.
    if await asyncio.to_thread(_playing_playlist_id) == playlist_id:
        links = await asyncio.to_thread(get_links().playlist_links, playlist_id)
        if body.shuffle is not None or body.loop is not None:
            await _run_player(
                get_player().set_playlist_modes, links, shuffle=body.shuffle, loop=body.loop
            )
        if body.link_ids is not None:
            # Shuffled: membership only — the order is random on purpose.
            await _run_player(get_player().sync_playlist, links, reorder=not playlist["shuffle"])
    return playlist


@app.delete("/api/links/playlists/{playlist_id}", dependencies=[Depends(require_token)])
async def delete_link_playlist(playlist_id: str) -> dict:
    if not await asyncio.to_thread(get_links().delete_playlist, playlist_id):
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}")
    return {"ok": True, "removed": playlist_id}


@app.post("/api/play/link-playlist/{playlist_id}")
async def play_link_playlist(playlist_id: str, start: int | None = Query(default=None)) -> dict:
    links = get_links()
    playlist = links.get_playlist(playlist_id)
    if not playlist:
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}")
    meta = {"name": playlist["name"], "genre": "Playlist", "playlist_id": playlist_id}
    result = await _run_player(
        get_player().play_link_playlist,
        links.playlist_links(playlist_id),
        meta,
        start=start,
        shuffle=playlist["shuffle"],
        loop=playlist["loop"],
    )
    await _ensure_viz_for_clients()
    return result


@app.put("/api/links/cookies/{platform}", dependencies=[Depends(require_token)])
async def set_link_cookies(platform: str, body: CookiesBody) -> dict:
    try:
        return await asyncio.to_thread(get_links().set_cookies, platform, body.content)
    except LinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/links/cookies/{platform}", dependencies=[Depends(require_token)])
async def delete_link_cookies(platform: str) -> dict:
    try:
        return await asyncio.to_thread(get_links().delete_cookies, platform)
    except LinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/links", dependencies=[Depends(require_token)])
async def add_link(body: LinkBody) -> dict:
    try:
        return await asyncio.to_thread(get_links().add, body.url)
    except LinkError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.delete("/api/links/{link_id}", dependencies=[Depends(require_token)])
async def delete_link(link_id: str) -> dict:
    if not await asyncio.to_thread(get_links().delete, link_id):
        raise HTTPException(status_code=404, detail=f"unknown link: {link_id}")
    return {"ok": True, "removed": link_id}


@app.post("/api/play/link/{link_id}")
async def play_link(link_id: str) -> dict:
    link = get_links().get(link_id)
    if not link:
        raise HTTPException(status_code=404, detail=f"unknown link: {link_id}")
    meta = {
        "name": link.get("title"),
        "genre": PLATFORM_LABELS.get(link.get("platform", ""), "Web"),
        "link_id": link_id,
        "platform": link.get("platform"),
        "is_live": bool(link.get("is_live")),
    }
    result = await _run_player(get_player().play_link, link["url"], meta)
    await _ensure_viz_for_clients()
    return result


@app.post("/api/play/file")
async def play_file(body: PlayFileBody) -> dict:
    result = await _run_player(get_player().play_file, body.path)
    await _ensure_viz_for_clients()
    return result


@app.post("/api/play/folder")
async def play_folder(body: PlayFolderBody) -> dict:
    result = await _run_player(
        get_player().play_folder,
        body.source,
        body.path,
        recursive=body.recursive,
        shuffle=body.shuffle,
        loop=body.loop,
        start_path=body.start_path,
    )
    await _ensure_viz_for_clients()
    return result


@app.put("/api/play/folder/modes")
async def folder_modes(body: QueueModesBody) -> dict:
    """Shuffle/loop for the folder that is playing, applied live."""
    player = get_player()
    paths = await asyncio.to_thread(player.folder_paths_playing)
    if paths is None:
        raise HTTPException(status_code=409, detail="no folder is playing")
    await _run_player(player.set_file_queue_modes, paths, shuffle=body.shuffle, loop=body.loop)
    changes = {k: v for k, v in (("shuffle", body.shuffle), ("loop", body.loop)) if v is not None}
    await asyncio.to_thread(player.update_saved_meta, **changes)
    return {"ok": True, **changes}


def _playing_file_playlist_id() -> str | None:
    return get_player().queue_playing("file_playlist")


@app.get("/api/files/playlists")
async def list_file_playlists() -> dict:
    return {"playlists": await asyncio.to_thread(get_file_playlists().public)}


@app.post("/api/files/playlists", dependencies=[Depends(require_token)])
async def create_file_playlist(body: FilePlaylistCreateBody) -> dict:
    try:
        return await asyncio.to_thread(get_file_playlists().create, body.name, body.paths)
    except FilePlaylistError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


async def _sync_playing_file_playlist(playlist: dict, *, modes: QueueModesBody | None, paths_changed: bool) -> None:
    if await asyncio.to_thread(_playing_file_playlist_id) != playlist["id"]:
        return
    player = get_player()
    if modes and (modes.shuffle is not None or modes.loop is not None):
        await _run_player(player.set_file_queue_modes, playlist["paths"], shuffle=modes.shuffle, loop=modes.loop)
    if paths_changed:
        # Shuffled: membership only — the order is random on purpose.
        await _run_player(player.sync_file_queue, playlist["paths"], reorder=not playlist["shuffle"])


@app.post("/api/files/playlists/{playlist_id}/add", dependencies=[Depends(require_token)])
async def add_to_file_playlist(playlist_id: str, body: FilePlaylistAddBody) -> dict:
    try:
        playlist, added = await asyncio.to_thread(get_file_playlists().add, playlist_id, body.paths)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}") from exc
    except FilePlaylistError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if added:
        await _sync_playing_file_playlist(playlist, modes=None, paths_changed=True)
    return {"id": playlist["id"], "name": playlist["name"], "added": added, "count": len(playlist["paths"])}


@app.put("/api/files/playlists/{playlist_id}", dependencies=[Depends(require_token)])
async def update_file_playlist(playlist_id: str, body: FilePlaylistUpdateBody) -> dict:
    try:
        playlist = await asyncio.to_thread(
            get_file_playlists().update,
            playlist_id,
            name=body.name,
            paths=body.paths,
            shuffle=body.shuffle,
            loop=body.loop,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}") from exc
    except FilePlaylistError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    await _sync_playing_file_playlist(
        playlist, modes=QueueModesBody(shuffle=body.shuffle, loop=body.loop), paths_changed=body.paths is not None
    )
    return playlist


@app.delete("/api/files/playlists/{playlist_id}", dependencies=[Depends(require_token)])
async def delete_file_playlist(playlist_id: str) -> dict:
    if not await asyncio.to_thread(get_file_playlists().delete, playlist_id):
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}")
    return {"ok": True, "removed": playlist_id}


@app.post("/api/play/file-playlist/{playlist_id}")
async def play_file_playlist(playlist_id: str, start: int | None = Query(default=None)) -> dict:
    playlist = await asyncio.to_thread(get_file_playlists().get, playlist_id)
    if not playlist:
        raise HTTPException(status_code=404, detail=f"unknown playlist: {playlist_id}")
    if not playlist["paths"]:
        raise HTTPException(status_code=400, detail="this playlist is empty")
    meta = {"name": playlist["name"], "genre": "Playlist", "playlist_id": playlist_id}
    result = await _run_player(
        get_player().play_file_queue,
        playlist["paths"],
        meta,
        source="file_playlist",
        start=start,
        shuffle=playlist["shuffle"],
        loop=playlist["loop"],
    )
    await _ensure_viz_for_clients()
    return result


@app.post("/api/transport/pause")
async def transport_pause() -> dict:
    return await _run_player(get_player().pause, True)


@app.post("/api/transport/resume")
async def transport_resume() -> dict:
    return await _run_player(get_player().pause, False)


@app.post("/api/transport/toggle")
async def transport_toggle() -> dict:
    return await _run_player(get_player().toggle_pause)


@app.post("/api/transport/seek")
async def transport_seek(body: SeekBody) -> dict:
    return await _run_player(get_player().seek, body.position)


def _stream_settings_payload() -> dict:
    return {
        **stream_settings.read(cfg_get),
        "defaults": stream_settings.defaults(),
        "retries_supported": stream_settings.ffmpeg_has_max_retries(),
    }


@app.get("/api/stream-settings")
async def get_stream_settings() -> dict:
    return await asyncio.to_thread(_stream_settings_payload)


@app.put("/api/stream-settings", dependencies=[Depends(require_token)])
async def put_stream_settings(body: StreamSettingsBody) -> dict:
    raw = _dump(body)
    reset = raw.pop("reset")
    patch = stream_settings.defaults() if reset else {k: v for k, v in raw.items() if v is not None}
    try:
        clean = stream_settings.validate(patch)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    def _save() -> dict:
        for key, value in clean.items():
            cfg_set(stream_settings.CFG_KEY[key], stream_settings.to_yaml_value(value))
        return stream_settings.read(cfg_get)

    current = await asyncio.to_thread(_save)
    # Live, so nothing needs a restart (see mpv_properties for what applies when).
    await _run_player(get_player().apply_stream_settings, current)
    return await asyncio.to_thread(_stream_settings_payload)


# ── recordings ────────────────────────────────────────────────────────
class RecordingRenameBody(BaseModel):
    name: str = ""


def _recorder():
    return get_player().recorder


async def _recorder_call(fn, *args):
    from backend.services.recorder import RecorderError

    try:
        return await asyncio.to_thread(fn, *args)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail="unknown recording") from exc
    except RecorderError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/recordings")
async def list_recordings() -> dict:
    rec = _recorder()

    def _read() -> dict:
        try:
            target = str(rec.target_dir())
        except ValueError:
            target = None
        return {
            "status": rec.status(),
            "items": rec.list(),
            "settings": rec.settings(),
            "target_dir": target,
            "usb_available": rec.usb_dir() is not None,
            "space": rec.free_space(),
        }

    return await asyncio.to_thread(_read)


@app.post("/api/recordings/start", dependencies=[Depends(require_token)])
async def start_recording() -> dict:
    return await _recorder_call(_recorder().start)


@app.post("/api/recordings/stop", dependencies=[Depends(require_token)])
async def stop_recording() -> dict:
    return await _recorder_call(_recorder().stop)


@app.put("/api/recordings/{rec_id}", dependencies=[Depends(require_token)])
async def rename_recording(rec_id: str, body: RecordingRenameBody) -> dict:
    return await _recorder_call(_recorder().rename, rec_id, body.name)


@app.delete("/api/recordings/{rec_id}", dependencies=[Depends(require_token)])
async def delete_recording(rec_id: str) -> dict:
    await _recorder_call(_recorder().delete, rec_id)
    return {"ok": True}


@app.get("/api/recordings/{rec_id}/download")
async def download_recording(rec_id: str):
    path = await _recorder_call(_recorder().resolve, rec_id)
    return FileResponse(path, filename=path.name)


@app.post("/api/play/recording/{rec_id}")
async def play_recording(rec_id: str) -> dict:
    path = await _recorder_call(_recorder().resolve, rec_id)
    result = await _run_player(get_player().play_recording, path, {"name": path.stem})
    await _ensure_viz_for_clients()
    return result


@app.post("/api/transport/next")
async def transport_next() -> dict:
    return await _run_player(get_player().playlist_step, True)


@app.post("/api/transport/prev")
async def transport_prev() -> dict:
    return await _run_player(get_player().playlist_step, False)


@app.post("/api/transport/live")
async def transport_live() -> dict:
    return await _run_player(get_player().go_live)


@app.post("/api/transport/stop")
async def transport_stop() -> dict:
    return await _run_player(get_player().stop)


@app.put("/api/volume")
async def set_volume(body: VolumeBody) -> dict:
    return await _run_player(get_player().set_volume, body.level)


class MuteBody(BaseModel):
    muted: bool


@app.put("/api/mute", dependencies=[Depends(require_token)])
async def set_mute(body: MuteBody) -> dict:
    """Mute every output at once (mpv's mute), or unmute."""
    return await _run_player(get_player().set_mute, body.muted)


@app.put("/api/volume/follow")
async def set_volume_follow(body: VolumeFollowBody) -> dict:
    return await _run_player(get_player().set_volume_follow, body.enabled)


@app.get("/api/usb")
async def list_usb() -> list[dict]:
    # In a thread: without a cache this is a full recursive scan of the stick,
    # which on the event loop stalled every request and the VU stream with it.
    return await asyncio.to_thread(get_player().list_usb)


@app.post("/api/usb/scan")
async def scan_usb() -> list[dict]:
    # usb_automount.sh calls this on every plug and unplug.
    files_svc.forget_index("usb")
    return await _run_player(get_player().scan_usb)


@app.get("/api/files/sources")
async def files_sources() -> list[dict]:
    return await asyncio.to_thread(files_svc.list_sources)


@app.get("/api/files/browse")
async def files_browse(source: str = Query(...), path: str = Query(default="")) -> dict:
    try:
        return await asyncio.to_thread(files_svc.browse, source, path)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/files/search")
async def files_search(
    source: str = Query(...), path: str = Query(default=""), q: str = Query(default="", max_length=200)
) -> dict:
    try:
        return await asyncio.to_thread(files_svc.search, source, path, q)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/files/drives", dependencies=[Depends(require_token)])
async def files_add_drive(body: NetworkDriveBody) -> dict:
    try:
        return await asyncio.to_thread(files_svc.add_network_drive, _dump(body))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/files/drives/{drive_id}/mount", dependencies=[Depends(require_token)])
async def files_mount_drive(drive_id: str) -> dict:
    try:
        result = await asyncio.to_thread(files_svc.mount_drive, drive_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    if not result.get("ok"):
        raise HTTPException(status_code=502, detail=result.get("detail") or "mount failed")
    return result


@app.delete("/api/files/drives/{drive_id}", dependencies=[Depends(require_token)])
async def files_remove_drive(drive_id: str) -> dict:
    try:
        return await asyncio.to_thread(files_svc.remove_network_drive, drive_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@app.get("/api/eq")
async def eq_status() -> dict:
    return get_player().eq.active_preset()


@app.put("/api/eq/enabled")
async def eq_enabled(body: EqBody) -> dict:
    player = get_player()
    await _run_player(player.eq.set_enabled, body.enabled)
    await _run_player(player.refresh_audio_filters)
    return player.eq.active_preset()


@app.put("/api/eq/preset/{preset_id}")
async def eq_preset(preset_id: str) -> dict:
    player = get_player()
    await _run_player(player.eq.set_preset, preset_id)
    await _run_player(player.refresh_audio_filters)
    return player.eq.active_preset()


@app.put("/api/eq/custom")
async def eq_custom(body: EqBandsBody) -> dict:
    player = get_player()
    await _run_player(player.eq.set_custom_bands, body.bands)
    await _run_player(player.refresh_audio_filters)
    return player.eq.active_preset()


@app.get("/api/eq/presets")
async def eq_presets() -> list[dict]:
    return get_player().eq.list_presets()


def require_bt_on() -> None:
    from backend.services.bluetooth import switched_off

    if switched_off():
        raise HTTPException(status_code=409, detail="Bluetooth is switched off. Turn it on first")


class BtPowerBody(BaseModel):
    on: bool = True


@app.post("/api/bt/power", dependencies=[Depends(require_token)])
async def bt_power(body: BtPowerBody) -> dict:
    """Bluetooth on or off, live. Every watcher stands down while it is off."""
    from backend.services.scripts import run_script

    proc = await asyncio.to_thread(run_script, "bt_power.sh", "on" if body.on else "off", timeout=60)
    if proc.returncode != 0:
        raise HTTPException(status_code=500, detail=(proc.stderr or "").strip()[-300:] or "bt_power.sh failed")
    return await asyncio.to_thread(read_bt_status)


@app.get("/api/bt/status")
async def bt_status(refresh: bool = Query(default=False)) -> dict:
    if refresh:
        return await asyncio.to_thread(refresh_bt_status)
    # to_thread: read_bt_status may run a blocking bluetoothctl reconcile
    return await asyncio.to_thread(read_bt_status)


@app.post("/api/bt/connect", dependencies=[Depends(require_bt_on)])
async def bt_connect_endpoint(body: BtConnectBody | None = None) -> dict:
    mac = body.mac if body else None
    result = await asyncio.to_thread(bt_connect, mac)
    if result.get("ok") and (result.get("bt") or {}).get("connected"):
        result["resumed"] = await _resume_if_idle()
    return result


@app.get("/api/bt/devices")
async def bt_devices() -> list[dict]:
    return await asyncio.to_thread(list_devices)


@app.post("/api/bt/scan", dependencies=[Depends(require_bt_on)])
async def bt_scan(seconds: int = Query(default=12, ge=5, le=60)) -> dict:
    return await asyncio.to_thread(scan_devices, seconds)


@app.post("/api/bt/scan/start", dependencies=[Depends(require_bt_on)])
async def bt_scan_start(seconds: int = Query(default=25, ge=5, le=60)) -> dict:
    return await asyncio.to_thread(start_scan, seconds)


@app.post("/api/bt/pair", dependencies=[Depends(require_token), Depends(require_bt_on)])
async def bt_pair_endpoint(body: BtMacBody) -> dict:
    result = await asyncio.to_thread(pair_device, body.mac.strip())
    if not result.get("ok"):
        raise HTTPException(
            status_code=500,
            detail=result.get("stderr") or result.get("stdout") or "pair failed",
        )
    return result


@app.post("/api/bt/unpair", dependencies=[Depends(require_token)])
async def bt_unpair_endpoint(body: BtMacBody) -> dict:
    result = await asyncio.to_thread(remove_device, body.mac.strip())
    if not result.get("ok"):
        raise HTTPException(
            status_code=500,
            detail=result.get("stderr") or result.get("detail") or "unpair failed",
        )
    return result


@app.post("/api/bt/codec", dependencies=[Depends(require_token), Depends(require_bt_on)])
async def bt_codec_endpoint(body: BtCodecBody) -> dict:
    result = await asyncio.to_thread(select_codec, body.codec.strip(), body.mac)
    resumed = await _resume_if_idle()
    if not result.get("ok"):
        raise HTTPException(
            status_code=500,
            detail=result.get("stderr") or result.get("detail") or "codec switch failed",
        )
    result["resumed"] = resumed
    return result


@app.post("/api/bt/primary", dependencies=[Depends(require_token)])
async def bt_primary_endpoint(body: BtMacBody) -> dict:
    result = await asyncio.to_thread(set_primary, body.mac.strip())
    if not result.get("ok"):
        raise HTTPException(
            status_code=500,
            detail=result.get("stderr") or result.get("detail") or "set primary failed",
        )
    result["resumed"] = await _resume_if_idle(wait_mpv=12)
    return result


@app.get("/api/audio/verify")
async def audio_verify(
    test_tone: bool = Query(default=False),
    require_playback: bool = Query(default=False),
) -> dict:
    return await _run_player(
        get_player().verify,
        test_tone=test_tone,
        require_playback=require_playback,
    )


@app.get("/api/network/status")
async def network_status() -> dict:
    return await asyncio.to_thread(read_network_status)


@app.get("/api/network/wifi/scan")
async def network_wifi_scan() -> dict:
    return await asyncio.to_thread(scan_wifi)


@app.post("/api/network/wifi", dependencies=[Depends(require_token)])
async def network_add_wifi(body: WifiBody) -> dict:
    if not body.ssid.strip():
        raise HTTPException(status_code=400, detail="ssid required")
    result = await asyncio.to_thread(add_wifi, body.ssid.strip(), body.password)
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("stderr") or "failed to save WiFi")
    return result


@app.get("/api/network/ethernet")
async def network_ethernet() -> dict:
    from backend.services import ethernet

    return await asyncio.to_thread(ethernet.status)


@app.put("/api/network/ethernet", dependencies=[Depends(require_token)])
async def network_ethernet_apply(body: EthernetBody) -> dict:
    """Apply wired IP settings on probation: they revert by themselves unless
    POST /api/network/ethernet/confirm arrives within revert_s seconds."""
    from backend.services import ethernet

    try:
        return await asyncio.to_thread(ethernet.apply, _dump(body))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc


@app.post("/api/network/ethernet/confirm", dependencies=[Depends(require_token)])
async def network_ethernet_confirm() -> dict:
    from backend.services import ethernet

    return await asyncio.to_thread(ethernet.confirm)


@app.post("/api/network/ethernet/revert", dependencies=[Depends(require_token)])
async def network_ethernet_revert() -> dict:
    from backend.services import ethernet

    return await asyncio.to_thread(ethernet.revert)


@app.post("/api/network/captive/start", dependencies=[Depends(require_token)])
async def network_captive_start() -> dict:
    result = await asyncio.to_thread(captive_start)
    if not result.get("ok"):
        raise HTTPException(status_code=500, detail=result.get("detail", "captive start failed"))
    return result


@app.post("/api/network/captive/stop", dependencies=[Depends(require_token)])
async def network_captive_stop() -> dict:
    return await asyncio.to_thread(captive_stop)


@app.delete("/api/network/wifi/{network_id}", dependencies=[Depends(require_token)])
async def network_forget_wifi(network_id: str) -> dict:
    if not network_id.strip():
        raise HTTPException(status_code=400, detail="network id required")
    result = await asyncio.to_thread(forget_wifi, network_id.strip())
    if not result.get("ok"):
        raise HTTPException(status_code=404, detail=result.get("stderr") or "forget failed")
    return result


@app.post("/api/radio/detect", dependencies=[Depends(require_token)])
async def radio_detect() -> dict:
    """Probe the header again (after fitting the board with the power off)."""
    if _leds_enabled:
        raise HTTPException(status_code=409, detail="Turn the Blinkt LEDs off first; they use GPIO 23")
    await asyncio.to_thread(_gpio().scan)
    radio = get_radio()
    return {"fitted": radio.fitted, "state": radio.state()}


@app.get("/api/hardware")
async def hardware() -> dict:
    """GPIO boards found on the header and the feature that is on."""
    return await asyncio.to_thread(_gpio().summary)


@app.post("/api/hardware/scan", dependencies=[Depends(require_token)])
async def hardware_scan() -> dict:
    if _leds_enabled:
        raise HTTPException(status_code=409, detail="Turn the Blinkt LEDs off first; they use GPIO 23")
    return await asyncio.to_thread(_gpio().scan)


# --- FM transmitter (GPIO 4) ------------------------------------------------

FMTX_NOTICE = (
    "Transmitting on FM without a licence is illegal in most countries, at any power. "
    "The GPIO output is a square wave full of harmonics that can disturb aviation and "
    "emergency bands: use it only through a low-pass filter into a dummy load or a "
    "receiver connected by cable, at the lowest power. You are responsible for what "
    "this box transmits."
)


@app.get("/api/fmtx")
async def fmtx_state() -> dict:
    def _state() -> dict:
        body = _fmtx().state()
        body["offered"] = _gpio().fmtx_offered()
        body["refusal"] = _gpio().refusal("fmtx") if not body["on"] else ""
        body["notice"] = FMTX_NOTICE
        return body

    return await asyncio.to_thread(_state)


@app.get("/api/fmtx/meters")
async def fmtx_meters() -> dict:
    """Polled 4x a second while the FM TX tab is open: two small file reads."""
    return await asyncio.to_thread(_fmtx().meters)


@app.put("/api/fmtx", dependencies=[Depends(require_token)])
async def fmtx_update(body: dict) -> dict:
    changes = {k: v for k, v in (body or {}).items() if k != "notice_accepted_at"}
    try:
        await asyncio.to_thread(_fmtx().update, changes)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return await fmtx_state()


class FmTxPowerBody(BaseModel):
    on: bool = False
    accept_notice: bool = False


@app.post("/api/fmtx/power", dependencies=[Depends(require_token)])
async def fmtx_power(body: FmTxPowerBody) -> dict:
    """On: only with nothing on the header, after the legal notice was accepted
    once; the Blinkt goes off first. Off: always."""
    global _leds_enabled
    svc = _fmtx()
    if not body.on:
        await asyncio.to_thread(svc.stop)
        return await fmtx_state()
    why = await asyncio.to_thread(_gpio().refusal, "fmtx")
    if why:
        raise HTTPException(status_code=409, detail=why)
    settings = await asyncio.to_thread(svc.settings)
    if not settings["notice_accepted_at"]:
        if not body.accept_notice:
            raise HTTPException(status_code=428, detail="Accept the notice first")
        stamp = time.strftime("%Y-%m-%dT%H:%M:%S%z")
        await asyncio.to_thread(cfg_set, "fmtx.notice_accepted_at", stamp)
    if _leds_enabled:
        _leds_enabled = False
        await asyncio.to_thread(cfg_set, "leds.enabled", "false")
        await asyncio.sleep(0.5)  # the LED worker releases its pins
    try:
        await asyncio.to_thread(svc.start)
    except RuntimeError as exc:
        raise HTTPException(status_code=500, detail=str(exc)) from exc
    return await fmtx_state()


@app.get("/api/codec")
async def codec_state() -> dict:
    def state() -> dict:
        out = _codec().state()
        out["leds"] = _codec_leds().state()
        return out

    return await asyncio.to_thread(state)


@app.put("/api/codec", dependencies=[Depends(require_token)])
async def codec_update(body: dict) -> dict:
    """Switches (line_out, speaker, line_in, mic) and levels in dB. Turning a
    wired output on or off restarts mpv onto the new output."""
    try:
        await asyncio.to_thread(_codec().update, body or {})
        return await codec_state()
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


class CodecPlayBody(BaseModel):
    input: str = "line_in"


@app.get("/api/usb-audio")
async def usb_audio_state() -> dict:
    return await asyncio.to_thread(_usb_audio().state)


@app.put("/api/usb-audio", dependencies=[Depends(require_token)])
async def usb_audio_update(body: dict) -> dict:
    """enabled, device (USB id), level_db, pan. Switching it moves the sound."""
    try:
        return await asyncio.to_thread(_usb_audio().update, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.get("/api/outputs")
async def outputs_state() -> dict:
    return await asyncio.to_thread(_outputs().state)


@app.put("/api/outputs", dependencies=[Depends(require_token)])
async def outputs_update(body: dict) -> dict:
    """Sound Processing: together, wired_delay_ms, bt_pan, bt_volume, the USB
    card's usb_db and usb_pan, and the Codec Zero's line_out_db, line_out_pan, speaker_db, speaker_channel."""
    try:
        return await asyncio.to_thread(_outputs().update, body or {})
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/outputs/test", dependencies=[Depends(require_token)])
async def outputs_test() -> dict:
    """Wired channel test: a low tone left, then a higher one right."""
    try:
        return await asyncio.to_thread(_outputs().channel_test)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@app.post("/api/codec/play", dependencies=[Depends(require_token)])
async def codec_play(body: CodecPlayBody) -> dict:
    try:
        return await asyncio.to_thread(_codec().play, body.input)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except MpvError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


@app.post("/api/codec/stop", dependencies=[Depends(require_token)])
async def codec_stop() -> dict:
    return await asyncio.to_thread(_codec().stop)


_radio_setup = None


def _get_radio_setup():
    global _radio_setup
    if _radio_setup is None:
        from backend.services.radio_setup import RadioSetup

        _radio_setup = RadioSetup(INSTALL_DIR, get_radio(), cfg_set)
    return _radio_setup


def _radio_setup_refusal() -> str:
    """Why the setup dialog may not go on, or "" (GPIO one-feature policy)."""
    if not get_radio().board_supported():
        return "The DABBoard needs a Pi Zero 2 W or Pi 3 A+"
    why = _gpio().refusal("dabboard")
    if not why and _leds_fitted():
        why = "A Blinkt strip is marked as fitted. Remove it and turn that setting off first"
    return why


@app.get("/api/radio/setup")
async def radio_setup_status() -> dict:
    return await asyncio.to_thread(_get_radio_setup().status)


@app.post("/api/radio/setup/fetch", dependencies=[Depends(require_token)])
async def radio_setup_fetch() -> dict:
    why = await asyncio.to_thread(_radio_setup_refusal)
    if why:
        raise HTTPException(status_code=409, detail=why)
    setup = _get_radio_setup()
    setup.fetch()
    return await asyncio.to_thread(setup.status)


class RadioSetupInstallBody(BaseModel):
    accept_licence: bool = False


@app.post("/api/radio/setup/install", dependencies=[Depends(require_token)])
async def radio_setup_install(body: RadioSetupInstallBody) -> dict:
    if not body.accept_licence:
        raise HTTPException(status_code=400, detail="The licence must be accepted to install")
    why = await asyncio.to_thread(_radio_setup_refusal)
    if why:
        raise HTTPException(status_code=409, detail=why)
    setup = _get_radio_setup()
    try:
        setup.install()
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    return await asyncio.to_thread(setup.status)


@app.post("/api/radio/setup/cancel", dependencies=[Depends(require_token)])
async def radio_setup_cancel() -> dict:
    setup = _get_radio_setup()
    await asyncio.to_thread(setup.cancel)
    return await asyncio.to_thread(setup.status)


@app.get("/api/radio")
async def radio_status() -> dict:
    return await asyncio.to_thread(get_radio().status)


@app.post("/api/radio/play")
async def radio_play(body: RadioPlayBody) -> dict:
    result = await _run_player(get_radio().play, body.frequency_khz)
    await _ensure_viz_for_clients()
    return result


@app.post("/api/radio/tune")
async def radio_tune(body: RadioTuneBody) -> dict:
    return await _run_player(get_radio().tune, body.frequency_khz)


@app.post("/api/radio/seek")
async def radio_seek(body: RadioSeekBody) -> dict:
    return await _run_player(get_radio().seek, body.up)


@app.post("/api/radio/mono")
async def radio_mono(body: RadioMonoBody) -> dict:
    return await _run_player(get_radio().set_mono, body.enabled)


@app.post("/api/radio/stop")
async def radio_stop() -> dict:
    return await _run_player(get_radio().stop)


@app.post("/api/radio/scan")
async def radio_scan() -> dict:
    return await _run_player(get_radio().start_scan)


@app.post("/api/radio/presets")
async def radio_add_preset(body: RadioPresetBody) -> dict:
    return await _run_player(get_radio().add_preset, body.name, body.frequency_khz)


@app.delete("/api/radio/presets/{frequency_khz}")
async def radio_delete_preset(frequency_khz: int) -> dict:
    return await _run_player(get_radio().delete_preset, frequency_khz)


class HostnameBody(BaseModel):
    name: str = ""
    force: bool = False


# ── optional web login (nginx basic auth; scripts/web_auth.sh) ───────────
class AuthBody(BaseModel):
    enabled: bool
    username: str | None = None
    # None/"" = keep the current password ("safydo" when there is none yet).
    password: str | None = None


def _web_auth(*args: str, password: str = "") -> dict:
    from backend.services.scripts import TIMEOUT_RC, last_error, run_script

    # The password goes on stdin, never into argv (visible in ps).
    proc = run_script("web_auth.sh", *args, timeout=30, input=password + "\n" if password else "")
    if proc.returncode != 0:
        status = 504 if proc.returncode == TIMEOUT_RC else 400
        raise HTTPException(status_code=status, detail=last_error(proc, "web login change failed"))
    try:
        return json.loads(proc.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError) as exc:
        raise HTTPException(status_code=500, detail="web login: unexpected script output") from exc


@app.get("/api/auth")
async def auth_status() -> dict:
    return await asyncio.to_thread(_web_auth, "status")


@app.put("/api/auth", dependencies=[Depends(require_token)])
async def auth_set(body: AuthBody) -> dict:
    password = body.password or ""
    if "\n" in password or "\r" in password:
        raise HTTPException(status_code=400, detail="password must be one line")
    if len(password) > 128:
        raise HTTPException(status_code=400, detail="password: at most 128 characters")
    if body.enabled:
        args = ["enable"] + ([body.username.strip()] if body.username and body.username.strip() else [])
        result = await asyncio.to_thread(_web_auth, *args, password=password)
    else:
        result = await asyncio.to_thread(_web_auth, "disable")
    return result


@app.post("/api/system/hostname", dependencies=[Depends(require_token)])
async def system_hostname(body: HostnameBody) -> dict:
    from backend.services.system import set_hostname

    try:
        return await asyncio.to_thread(set_hostname, body.name, body.force)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


# --- MQTT control ---------------------------------------------------------
@app.get("/api/mqtt")
async def mqtt_get() -> dict:
    return await asyncio.to_thread(_mqtt().public)


@app.put("/api/mqtt", dependencies=[Depends(require_token)])
async def mqtt_put(body: dict) -> dict:
    """Settings → MQTT. The password is write-only: send it to change it,
    clear_password to remove it, leave it out to keep it."""
    from backend.services.mqtt_bridge import MqttError

    try:
        return await asyncio.to_thread(_mqtt().update, body or {})
    except MqttError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.put("/api/mqtt/tls/{kind}", dependencies=[Depends(require_token)])
async def mqtt_tls_put(kind: str, request: Request) -> dict:
    """CA, client certificate or client key, as raw PEM in the body."""
    from backend.services.mqtt_bridge import MqttError

    data = await request.body()
    try:
        return await asyncio.to_thread(_mqtt().set_tls_file, kind, data)
    except MqttError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.delete("/api/mqtt/tls/{kind}", dependencies=[Depends(require_token)])
async def mqtt_tls_delete(kind: str) -> dict:
    from backend.services.mqtt_bridge import MqttError

    try:
        return await asyncio.to_thread(_mqtt().set_tls_file, kind, None)
    except MqttError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@app.post("/api/mqtt/reconnect", dependencies=[Depends(require_token)])
async def mqtt_reconnect() -> dict:
    await asyncio.to_thread(_mqtt().apply)
    return await asyncio.to_thread(_mqtt().public)


@app.post("/api/system/reboot", dependencies=[Depends(require_token)])
async def system_reboot() -> dict:
    subprocess.Popen(["systemctl", "reboot"], start_new_session=True)
    return {"status": "rebooting"}


@app.post("/api/system/shutdown", dependencies=[Depends(require_token)])
async def system_shutdown() -> dict:
    script = INSTALL_DIR / "scripts" / "safe_shutdown.sh"
    if not script.is_file():
        raise HTTPException(status_code=500, detail="shutdown script missing")
    subprocess.Popen([str(script)], start_new_session=True)
    return {"status": "shutting_down"}


@app.get("/api/system/resources")
async def system_resources() -> dict:
    from backend.services import resources

    return await asyncio.to_thread(resources.snapshot, str(cfg_get("paths.usb_mount") or "/media/usb"))


@app.get("/api/system/diag", response_class=PlainTextResponse)
async def system_diag() -> str:
    """Diagnostic snapshot (BT/audio/network state + recent logs) for debugging
    playback/BT drop-outs. Runs scripts/diag.sh (backend is root) and returns it."""
    script = INSTALL_DIR / "scripts" / "diag.sh"
    if not script.is_file():
        raise HTTPException(status_code=500, detail="diag script missing")

    def _run() -> str:
        proc = subprocess.run(
            [str(script), "--stdout"], capture_output=True, text=True, errors="replace", timeout=40, check=False
        )
        return proc.stdout or proc.stderr or "(no diagnostic output)"

    return await asyncio.to_thread(_run)


@app.websocket("/ws/status")
async def ws_status(websocket: WebSocket) -> None:
    global _status_task
    await websocket.accept()
    _ws_clients.add(websocket)
    if _status_task is None or _status_task.done():
        _status_task = asyncio.create_task(_broadcast_status())
    try:
        player = get_player()

        def _initial_payload() -> dict:
            player.set_viz_active(True)
            player.spectrum.tick(analyze=True)
            payload = full_status(player, deep_check=False)
            payload["spectrum"] = {"bands": player.spectrum.levels(), "active": True}
            return payload

        await websocket.send_text(
            json.dumps(await asyncio.to_thread(_initial_payload))
        )
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _ws_clients.discard(websocket)