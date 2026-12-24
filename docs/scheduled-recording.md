# Scheduled recordings

**Settings → Utilities → Scheduled recordings.** A live show is recorded at its time: a station, FM, or a live web
link (a YouTube live stream). Files and podcasts are not offered, they can be played at any time.

Nothing is played out loud and what you listen to goes on. While a recording runs, a row under the playback
controls shows it, with Stop. The icon beside the Live badge shows the next one, red while recording.

## Setting one

From, to, and either days of the week or one date. A show may pass midnight and last up to 12 hours. Up to 50 can
be set, and 3 record at once. One set for a time that is already running starts at once and records the rest.

The file goes to the **Recordings** panel, in the format and place set under Settings → Recording. "Original" keeps
a station's own bytes; FM, which arrives as raw samples, becomes FLAC (the same samples, less room).

Each schedule shows how its last recording went: its length, or why it failed.

## Stations and links

The box fetches the stream a second time, so it uses the network twice when you listen to the same station. A
link is asked at that moment whether it is live. If it isn't, the box asks again until the time is over.
Sound only is fetched where the site offers it.

## FM

There is one tuner. While it records, FM stays on that frequency:

- Listening to the same frequency works, before, during and after.
- If someone listens to another frequency when a recording starts, they move to the recorded one.
- Changing the frequency, seeking and scanning are refused until it ends, or until you press Stop. An alarm set to another
  FM frequency falls back to its backup.
- With nobody listening the tuner is switched on for the recording and put back into reset after it. The
  DABBoard's vendor warns about losing power while its chip runs; that applies here too.

Both the player and the recording read the tuner through one shared ALSA capture (`config/alsa/52-safydo-fm.conf`).

## When something goes wrong

- **The station drops**: tried again after 2 to 30 s. The parts are joined into one file; the gap is missing.
- **The box restarts or loses power**: the show goes on being recorded when it is back. After a power cut it first
  waits for the time from the internet (3 minutes at most), because a Pi has no clock of its own.
- **The box was off for the whole show**: the schedule says "Missed".
- **The USB drive is pulled**: the rest goes to the main drive. The part on the drive is finished when it is back.
- **Under 200 MB free**: it doesn't start. Under 100 MB it ends, and the file is kept.
- **The sleep timer shuts the Pi down**: only after the recording, and not if something plays by then. The
  Shutdown button does not wait.

## Inside

`backend/services/schedules.py`; schedules in `/var/lib/audio-player/schedules.json`, running ones and their parts in
`schedule_runs.json`. One ffmpeg per recording, on the
network only through `guard_proxy.py`, which checks the address of every connection (a station may not send it into the LAN). ffmpeg has a
network namespace of its own that holds nothing but that proxy, so no address in a playlist gets around it. `RadioService.record_open/record_close` hold the tuner.
API: `GET|POST /api/schedules`, `PUT|DELETE /api/schedules/{id}`, `POST /api/schedules/{id}/stop`.
Tests: `python3 -m unittest tests.test_schedules`.
