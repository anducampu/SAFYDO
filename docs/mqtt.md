# MQTT control

SAFYDO can be driven from any MQTT client: Home Assistant, Node-RED, openHAB,
a phone app, `mosquitto_pub`. It is **off** until switched on in
Settings → General → Integrations → **MQTT control**. While it is on, the
**MQTT** tab holds the setup.

Code: `backend/services/mqtt_bridge.py` (runs inside the backend, one thread for
the connection and state, one for commands). Every command goes through the
backend's own HTTP API on `127.0.0.1:8000`, so MQTT gets exactly the checks the
web UI gets (one GPIO feature at a time, the FM TX legal notice, the speaker
rules, ...). Package: `python3-paho-mqtt` (install.sh). paho 1.6 (Bookworm) and
2.x (Trixie) are both handled.

## Connection

| Setting | Values |
|---|---|
| Server, port | name or IP, no scheme. 1883 plain, 8883 TLS (the port follows the Encryption choice when it is one of the two) |
| Transport | TCP (`mqtt://`, `mqtts://`) or WebSockets (`ws://`, `wss://`) + path |
| Protocol | MQTT 3.1.1 (default), 5, 3.1 |
| Encryption | **None**; **TLS/SSL, certificate verified** (secure); **TLS/SSL, not verified** (encrypted, but open to an impostor broker) |
| TLS version | 1.2 or newer (default), 1.3 only, 1.2 only |
| CA certificate | for a private or self-signed broker; empty = the system's trusted CAs |
| Client certificate + key | mutual TLS, only if the broker asks. Unencrypted PEM key |
| User name, password | the password is write-only: the API and UI only say whether one is saved |
| Client id | empty = `safydo-<hostname>` |
| Keepalive | 5-3600 s (30) |

Verified TLS checks the chain and the host name. Python 3.13's
`VERIFY_X509_STRICT` is turned off, because a home-made CA from
`openssl req -x509` has no keyUsage and was refused although it was valid.

Stored in `/var/lib/audio-player/mqtt/` (dir 0700, files 0600, root):
`settings.json`, `ca.pem`, `client.crt`, `client.key`. Not in player.yaml, so a
deploy never touches it and the secrets never sit in a world-readable file.

Status (in the tab and in `GET /api/mqtt`): connected, connecting, or not connected
with the reason (host not found, connection refused, certificate not trusted,
bad user name or password, not authorised, ...). A refused login is not retried
in a loop: once every 2 minutes, or at once on Save / Reconnect.

## Topics

Base topic: empty = `safydo/<hostname>`.

| Topic | Direction | What |
|---|---|---|
| `<base>/availability` | out, retained | `online` / `offline` (offline is also the last will) |
| `<base>/info` | out, retained | hostname, client id, format, the commands this box accepts |
| `<base>/status` | out | the whole state in the chosen format; on every change, and at least every *status interval* (60 s) |
| `<base>/alert` | out | a warning begins, gets worse or better, or ends: `{"id":"ram","level":"warning","value":86.0,"limit":85,"unit":"%","text":"…"}`; `id` is cpu, temperature, ram or disk, `level` warning, critical or ok. Not retained. The fields `health` (ok, warning, critical) and `alerts` (`cpu, ram`) hold the present state. All three only with **Warnings** on ([health.md](health.md)) |
| `<base>/state/<field>` | out, retained | one plain value per field, on change; `position` and `duration` only every *status interval* (switch "One topic per value") |
| `<base>/cmd` | in | a command and its arguments |
| `<base>/cmd/<name>` | in | the payload is the argument (`cmd/volume` ← `40`) |
| `<base>/result` | out | the reply to each command: `cmd`, `ok`, `detail`, and your `id` if you sent one |
| `<base>/data/<what>` | out | the answer to `get` |

State fields: `state` (playing, paused, idle), `source`, `station`,
`station_id`, `title`, `volume`, `muted`, `eq`, `eq_preset`, `live`,
`recording`, `bt_enabled`, `bt_connected`, `bt_device`, `bt_codec`,
`bt_bitrate`, `radio_state`, `radio_frequency_khz`, `radio_name`,
`usb_mounted`, plus `position` and `duration` (seconds).

`position` and `duration` change every second while something plays. On a
stream or FM, mpv's duration is the length of its cache, and that grows too.
So they never count as a change: they go out with the periodic publish only,
every *status interval*, and on the first publish after connecting. A change
to any other field goes out at once, together with the full `/status`. A live
source (stations, links marked live, FM, the Codec Zero inputs) has
`live: true` and no position or duration.

Booleans are `true`/`false`. An empty value clears the retained topic.

**Retained messages on the command topics are ignored**, so a command left on
the broker by mistake does not replay at every reconnect. (A retained publish
reaches an already connected SAFYDO as a normal message, so it still runs once.
That is how MQTT works.) An empty payload is ignored too, because that is how a
retained message is cleared.

## Formats

**Format** chooses what SAFYDO publishes. Commands are read in any of the three:

| | Command | Status / result |
|---|---|---|
| JSON | `{"cmd":"volume","value":40,"id":"a1"}`, `{"cmd":"outputs","bt_pan":-20}` | one JSON object |
| Text | `volume 40`, `play_stream Radio ZU`, `outputs bt_pan=-20 together=true` | `key=value` lines |
| CSV | `volume,40`, `play_url,https://x/live.mp3,My radio`, `outputs,bt_pan=-20` | a header row, then the values |

Text arguments are `key=value` only when every word starts with a plain key, so
a URL with `?a=b` stays one value. `true`/`false`/`on`/`off` and numbers are
converted.

## Commands

On/off commands take `on`, `off`, `toggle` (also true/false/1/0). Each group can
be switched off in the tab. A refused command answers `'<group>' commands are
switched off`. **System and api are off by default.**

| Group | Commands |
|---|---|
| playback | `play [station]`, `pause`, `resume`, `toggle`, `stop`, `next`, `prev`, `seek <s>`, `live`, `resume_last`, `sleep <minutes>` (0 = off; JSON `{"minutes": 30, "action": "fade"}` with fade, stop or shutdown, the last only with `system` on), `snooze`, `next_station`, `prev_station`, `next_favorite`, `prev_favorite` |
| sources | `play_stream <id, name, part of the name, or list number>`, `play_url <url> [name]`, `play_link <id>`, `play_playlist <id or name> [start]`, `play_file <path>`, `play_recording <id>`, `usb_scan` |
| volume | `volume <0-100>`, `volume_up [step]`, `volume_down [step]`, `mute [on/off/toggle]`, `volume_follow on/off` |
| sound | `eq on/off/toggle`, `eq_preset <id>`, `outputs key=value…`, `codec key=value…`, `usb_audio key=value…`, `hdmi key=value…`, `outputs_test`, `line_in on/off`, `mic on/off` |
| radio | `radio_play [MHz]`, `radio_tune <MHz>` (93.5 or 93500), `radio_seek up/down`, `radio_mono on/off`, `radio_stop`, `radio_scan`, `fmtx on/off` (the legal notice must have been accepted in the UI) |
| bluetooth | `bt_power on/off/toggle`, `bt_connect [mac]`, `bt_codec <codec>`, `bt_primary <mac>` |
| recording | `record on/off/toggle` |
| query | `get <what>`: status, streams, favorites, links, playlists, recordings, bt_devices, eq, eq_presets, outputs, codec, usb_audio, hdmi, radio, network |
| system | `reboot`, `shutdown` |
| api | `api` with `method`, `path`, `body`: any `/api/...` endpoint except the MQTT and login settings. GET answers on `<base>/data/api` |

The tab lists every command with an example in the chosen format
("Topics and commands").

## Examples

```sh
B=safydo/safydo
mosquitto_sub -h broker -t "$B/#" -v                    # watch everything
mosquitto_pub -h broker -t $B/cmd -m 'play_stream disco'
mosquitto_pub -h broker -t $B/cmd/volume -m 35
mosquitto_pub -h broker -t $B/cmd -m '{"cmd":"get","value":"favorites"}'
```

## Home Assistant

**Discovery** (MQTT tab → *Home Assistant discovery*, off by default): on
every connection SAFYDO publishes retained configs under
`<prefix>/<component>/<host>/<object>/config` (prefix `homeassistant`), and Home
Assistant creates a **device** named after the box, with:

| Entity | From | Command |
|---|---|---|
| sensors: State, Station, Title, Source, Speaker, Bluetooth codec, Health, Warnings | `state/<field>` | — |
| binary sensors: Speaker connected, Recording | `state/bt_connected`, `state/recording` | — |
| number: Volume (slider 0-100) | `state/volume` | `cmd/volume` |
| switches: Mute, Equalizer, Bluetooth, Record | `state/muted`, `eq`, `bt_enabled`, `recording` | `cmd/mute`, `eq`, `bt_power`, `record` (`on`/`off`) |
| buttons: Play/pause, Stop, Next station, Previous station | — | `cmd/toggle`, `stop`, `next_station`, `prev_station` |

- Entities that send commands appear only for the command groups allowed in
  the tab.
- Every entity follows `<base>/availability`, so it shows *unavailable* when
  the box is off.
- With discovery on, the per-field `state/` topics are published even if
  *One topic per value* is off.
- What was published is remembered in `/var/lib/audio-player/mqtt/ha.json`.
  When discovery is switched off, or a group, the prefix or the base topic
  changes, the configs no longer wanted get an empty retained message, and
  Home Assistant removes those entities.

Tested 2026-12-14 against Mosquitto with a separate bridge on the 3 A+:
- 17 configs published;
- 2 cleared when the volume group was switched off, the other 15 when
  discovery was switched off;
- nothing retained left on the broker;
- `cmd/volume` `46` and `cmd/mute` `off` answered ok.

It was not tested against a running Home Assistant.

Without discovery, by hand in `configuration.yaml`, a volume slider and the
current title:

```yaml
mqtt:
  number:
    - name: SAFYDO volume
      command_topic: safydo/safydo/cmd/volume
      state_topic: safydo/safydo/state/volume
      min: 0
      max: 100
      availability_topic: safydo/safydo/availability
  sensor:
    - name: SAFYDO title
      state_topic: safydo/safydo/state/title
  button:
    - name: SAFYDO play/pause
      command_topic: safydo/safydo/cmd/toggle
      payload_press: "press"
```

## Security

Anyone who can publish on `<base>/cmd` can do what the enabled groups allow.
Give SAFYDO its own broker user, with an ACL that allows only `<base>/#`, and
prefer verified TLS when the broker is not on the LAN. The `api` group is full
control of the box. `api` cannot reach `/api/mqtt*` or `/api/auth*`, so the
MQTT and login settings can't be changed over MQTT.

## API

- `GET /api/mqtt`: settings (no password), the status, the command catalogue
- `PUT /api/mqtt`: any subset of the settings; `password` to set it, `clear_password: true` to remove it
- `PUT /api/mqtt/tls/{ca|cert|key}` (raw PEM body), `DELETE /api/mqtt/tls/{kind}`
- `POST /api/mqtt/reconnect`

## Tested (3 A+, Trixie, paho 2.1, 2026-12-14)

The tests used Mosquitto 2.0.18 on the dev box. A wrong password gave "not
authorised" and was not retried in a loop. With the right one: online, info,
per-field state and status. These commands ran in JSON, text and CSV:
play_stream by part of the name, volume with an id, volume_up, mute toggle/off,
stop, get favorites, eq_presets, a bad preset (error relayed), reboot (refused,
group off), an unknown command. Connections tested:

- verified TLS without a CA (refused: not trusted), and with the CA uploaded
- TLS 1.3 only
- TLS without verification
- TLS on a plain port (error shown)
- WebSockets with MQTT 5
- mutual TLS: refused without the client certificate, connected with it

Backend RSS was 57 MB while connected.

Not built yet: Home Assistant MQTT discovery (entities appear by themselves).
