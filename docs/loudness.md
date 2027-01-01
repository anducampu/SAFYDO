# Equal loudness between stations

**Settings → Streams → Equal loudness.** Internet stations differ a lot: 27 dB between the quietest and the loudest
of 24 measured here. With this on, each station gets one fixed volume correction while it plays. Nothing is compressed
or limited, so quiet and loud moments within the music stay as they were.

- **Measuring** happens in the background, three stations at a time: about 50 seconds of each, by the broadcast
  standard EBU R128. It costs about 1 MB per station (more for FLAC) and 2 seconds of CPU at low priority, and waits
  while the station you are listening to is short of data. It is done three times, at least 4 hours apart, and
  averaged, because one sample can fall on the news. A station that doesn't answer is tried again after 6 hours.
- **A station is never raised past its own peaks**, so it can't distort. Speech and classical stations with loud
  peaks therefore stay a little quieter than the rest; the list says by how much.
- **Level**: Louder (-14 LUFS), Balanced (-18) or Most even (-23). Lower leaves more room for quiet stations. All of
  them play quieter than before, so turn the volume up once.
- **Everything else** (a station not measured yet, files, web links, FM, live inputs) gets the correction of the
  typical station, so changing to it is no jump either.
- A new measurement is used from the next time the station plays. Switching this on or off works at once.
- Each box measures for itself; station sync doesn't carry it.

## Inside

`backend/services/loudness.py`, tests in `tests/test_loudness.py`. Kept per address in
`/var/lib/audio-player/loudness.json`, written at most every 5 minutes while measuring. The gain is mpv's
`volume-gain` (mpv 0.38 or newer), apart from the volume and from the fades of alarms and the sleep timer. Mono is
measured as one channel, because mpv plays it 3 dB down on each of the two speakers. The sample is asked for with the
player's own user agent: some servers cut a browser off after 32 KB.

API: `GET|PUT /api/loudness` (`enabled`, `target`: loud, balanced, even), `POST /api/loudness/measure` (`id`, or all).
