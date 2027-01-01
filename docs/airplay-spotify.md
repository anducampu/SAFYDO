# Playing from a phone: AirPlay and Spotify Connect

Off by default. Settings → General → Modules:

- **AirPlay receiver**: an iPhone, iPad or Mac finds the box in its AirPlay list. AirPlay 1, so one box at a time
  from most apps. The program is [shairport-sync](https://github.com/mikebrady/shairport-sync), Debian's package.
- **Spotify Connect**: the Spotify app finds the box under *Devices*. Needs **Spotify Premium**. The program is
  [librespot](https://github.com/librespot-org/librespot), taken from the
  [raspotify](https://github.com/dtcooper/raspotify) package in a fixed, checked version. It is not made or
  supported by Spotify, so a change on their side can break it.

The box needs internet the first time you switch one on, to install it. The phone must be on the same network, and
shows the box by its hostname.

## How it behaves

- When the phone starts, it takes over from what is playing. The sound goes through the equalizer and to every output,
  like any other source.
- The phone's volume works **below** the box's own: it can turn itself down, but never louder than the box is set.
  If it is too quiet, turn the phone up first.
- Pause, skip and seek on the phone. The box offers Stop, which disconnects it, and so does choosing anything else.
- When the phone ends, or has been paused for 10 minutes, the box goes silent. Play brings back what was on before it.
- An alarm takes over from a phone, too.
- What a phone plays can't be recorded or sent on with Stream out.

## Inside

`backend/services/cast.py`. Each receiver is its own service (`audio-player-airplay`, `audio-player-spotify`), runs as the
user `safydo-cast` without any rights, and writes 44.1 kHz PCM into a pipe that mpv reads. They run only while
switched on. Measured on a Pi 3 A+: waiting, about 5 MB of memory for AirPlay and 7 MB for Spotify, and no CPU;
playing over AirPlay, 4 % of one core for the receiver and 9 % for the player. A receiver that crashes is started
again, and what it was playing ends as if the phone had stopped.

Anyone on your network can play to a receiver that is on, as anyone there can open the page.

Not playing? `journalctl -u audio-player-airplay -u audio-player-spotify`.
