# Backup and restore

Settings → System → **Backup and restore**. One zip with everything you set up, to keep on another machine: for a dead SD card, a second box, or a way back.

## What is in it

| Group | Content |
|---|---|
| Stations and logos | the whole list with order, hearts, colours, hidden ones, logos, loudness measurements |
| Web links | links and their playlists |
| Files | file playlists, network drives (without passwords) |
| FM | presets, scanned stations, mono choices |
| Utilities | alarms, scheduled recordings, timezone |
| Equalizer | presets and on/off |
| Player settings | recording, streams, panels, modules, loudness, Bluetooth behaviour |
| MQTT | everything but the password and certificates |
| This box's own setup | output levels, delays, displays, FM transmitter settings, station sync |

## What is not

- **Passwords, cookies, keys**: MQTT password and certificates, network drive passwords, account cookies, the Jamendo key, the web login, the HTTPS keys and switch. The API is open to the LAN, so whoever can press Backup could read them. Enter them again after a restore on a new card. On the same box the stored ones stay (the MQTT password only while broker, user name and connection security are the same).
- The MQTT command groups that are off by default (system, api) are not switched on by a file, and go off when it names another broker or connection; mount options of network drives other than plain connection tuning are left out.
- WiFi and wired network settings, the hostname, Bluetooth pairings.
- The volume, and the switches for boards on the GPIO header, the Codec Zero and the transmitter: those can drive pins another board uses, so they are switched on by hand.
- Recordings and music.

## Restore

Choose the file: it is checked and its content shown, nothing changes yet. Untick what you don't want. A ticked group **replaces** what is on the box; network drives are only added. A file from a box with another hostname has "This box's own setup" unticked. Entries that can't be used are counted and left out.

The player restarts and goes on with what was playing. **Undo the restore** puts back what was there before (one step, and it can be undone itself). A restore is refused while something records or an alarm rings.

With station sync on, a restored list is an edit like any other: the other box follows, and a large delete is held for your answer.

## How it works

`backend/services/backup.py`, `scripts/restore_restart.sh`, tests in `tests/test_backup.py`.

- `player.yaml` goes through a list of allowed keys (`SETTINGS`, `NEVER`). **A new section or data file the UI writes must be added there** and to `build()`.
- Everything is validated as if typed into the UI; file names in the zip are never used as paths.
- `POST /api/backup/check` keeps the file, `POST /api/backup/restore {token, groups}` sets it aside with a `before.zip` in `/var/lib/audio-player/backup/` (0700, holds the MQTT password for Undo, never served).
- It is applied at the start of the backend, before any service reads its files; a running service would write its own copy over them when it stops. A power cut applies it again, two tries at most.
- `GET /api/backup/file` works from a script: `curl -OJ http://<box>/api/backup/file` (add `-u user:password` with the web login on).
