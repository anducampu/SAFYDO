# Sleep timer and alarms

**Settings → Utilities.** Icons beside the Live badge show what is set: the minutes left of the sleep timer, and
the next alarm. A row under the playback controls appears only while the timer runs or an alarm rings.

## Sleep timer

15 minutes to 2 hours; +10 adds time. When it is up:

- **Fade out and stop**: the last minute fades to silence.
- **Stop at once**.
- **Shut down the Raspberry Pi**: fade out, stop, then a clean shutdown. Only unplugging and plugging in its power
  starts it again, and no alarm can ring until then.

Pressing Stop cancels the timer, except for the shutdown.

## The volume while it fades

The slider shows the level you hear, so it climbs with an alarm and falls with the sleep timer. Set the volume by
hand and it is yours: the alarm stops rising and stays there, also if it has to change to the backup. During a sleep
fade the music goes on fading from the level you set.

## Alarms

Up to 20. Each has a time, days (none: it rings once), what to play, a backup, a volume, how long it takes to
rise to it, a snooze time, and when it stops by itself.

**Try** rings it now. When you stop it, everything is as before: what was playing (a file or web link at the same
second, a live station live), the volume, mute, and a running sleep timer. If you start something else instead,
that stays and only the volume goes back. Try is refused while a recording runs, because it would end it.

- **It plays**: a station; FM on any frequency (with a tuner that is switched on); a web link or link playlist; a
  file, found by searching its name, or a file playlist; or the built-in chime. The form offers only what this box
  has. Files, links and playlists start over until you stop the alarm.
- **It has to make a sound.** If the source doesn't play, the backup is tried, then the chime, which is made on
  the box and needs no internet. A stream that dies or hangs while ringing is replaced the same way.
- **No output** (the speaker is off): it tries again every 20 seconds until its time is over.
- **Stop** anywhere (page, box button, MQTT) ends it. Choosing something else to play, or Pause, ends it too and
  leaves your choice playing, also while the alarm still waits for a speaker.
- It switches Mute all off and sets the main volume.
- A sleep timer still running is cancelled when an alarm rings.

### Bluetooth speakers

Many switch themselves off after some minutes of silence, and nothing can switch them on from outside. For a
speaker you wake up to: keep it on its charger, turn its auto-off off in the maker's app if there is one, or
use a wired output or a USB sound card.

### The clock

Alarms ring by the box's own timezone, which a fresh Raspberry Pi OS image sets to London. When it differs from
your phone's, the Alarms list says so and offers to change it. A Pi has no battery clock: after a power cut
its time is late until the network sets it. An alarm missed by less than 30 minutes still rings.

## Inside

`backend/services/timers.py`, tests in `tests/test_timers.py`. Alarms are kept in
`/var/lib/audio-player/alarms.json`; a running timer or alarm survives a backend restart
(`/run/audio-player/timers.json`). Fades use mpv's `volume-gain` (mpv 0.38 or newer): with the older mpv of
Bookworm the alarm starts at its full volume and the sleep timer stops without a fade.

API: `GET /api/timers`, `PUT /api/timers/sleep`, `POST|PUT|DELETE /api/alarms[/{id}]`, `POST /api/alarms/{id}/try`,
`POST /api/alarms/snooze|dismiss`, `PUT /api/clock`. MQTT: `sleep <minutes>` (or JSON with `minutes` and `action`: fade,
stop, shutdown), `snooze`, `stop`.
