# Stream out

Sends what plays to other players on your network, or to an Icecast server: stations, FM, files, web links and the Codec Zero's inputs. Settings → **Stream out**. Off by default.

It is a second path from the source, apart from the speakers. Volume, mute and the choice of outputs don't change it, and it works with no speaker at all. Pause does pause it.

## Where to

| Send to | What it is |
|---|---|
| **Players on the network** | Players connect to this box: `http://safydo.local:8010/live`, or `/live.m3u` for players that want a playlist file. Up to 20 at once |
| **Icecast on this box** | The same address, served by Icecast: its status page is at `http://safydo.local:8010/`. Up to 40 listeners |
| **Another Icecast server** | At home or elsewhere: address, port, username, password, with or without TLS |

Port and address (`/live`) can be changed. An icon beside **Live** shows that the stream goes out and how many listen.

## Codec

**Auto: the original** passes on the source's own packets without encoding again: MP3, AAC (also HE-AAC), Opus, Ogg Vorbis and FLAC, in the quality they come in.

- Sources in the same codec, sample rate and channels follow each other on one connection. When any of these changes, the stream starts again **at the same address** with the new codec. Listeners are disconnected at that moment; some players connect again by themselves, others need Play.
- What has no original (FM, live inputs, WAV) is encoded in the codec under **Without an original**.
- For a station it opens a second connection to it, so it uses the station's bitrate twice.
- While paused or stopped nothing is sent.

**A fixed codec** keeps everyone connected through every change of station, with silence in the gaps.

| Codec | kbps | Processor (Pi 3 A+, share of one of four cores) |
|---|---|---|
| Auto, original | the source's | 2 % |
| FLAC | lossless, about 800 | 10 % |
| HE-AAC v2 | 16-56 | 17 % |
| Opus | 32-256 | 22 % |
| AAC | 64-320 | 25 % |
| HE-AAC | 32-128 | 26 % |
| MP3 | 64-320 | 29 % |
| Ogg Vorbis | 64-320 | 29 % |

MP3 plays everywhere. Opus sounds best for its size. HE-AAC v2 is for very low bitrates; not every browser plays it.

Encoded streams get the station's loudness correction and the turntable curve. The equalizer only if **Equalizer for listeners too** is on. An original goes out as it is.

## Good to know

- Listeners hear it later than the speaker, by a few seconds: the player's own buffer.
- Titles reach listeners in MP3 and AAC. In Opus, Vorbis and FLAC they are not sent.
- The stream has its own port, so the web page's login does not protect it: anyone on the network can listen.
- Sending a station or music on to the public needs the owners' permission.
- The password is kept on the box only (`/var/lib/audio-player/restream.json`), never shown, and not part of a backup. It belongs to the server it was entered for: after changing the address, port or encryption, enter it again.

## How it works

- `backend/services/restream.py` follows the player once a second and writes the source to `/run/audio-player/restream/source.json`. `backend/services/restream_engine.py` does the rest as `audio-player-restream.service`, so restarting the backend does not cut listeners.
- Encoding: one ffmpeg decodes the source, a mixer with its own clock fills gaps with silence, one encoder runs all the time. HE-AAC comes from the fdk-aac library built for Bluetooth (`scripts/fdk_aac_pipe.py`); without it those two are not offered.
- FM is read from the tuner's shared capture; the Codec Zero's inputs are copied by `codec_meter.py`.
- ffmpeg reaches a station or link only through the checking proxy, as with scheduled recordings.
- Icecast runs only while Stream out is on and set to **Icecast on this box**. It has its own unit (`audio-player-icecast.service`) and generated passwords. Debian's `icecast2.service` is masked: it wants port 8000, the backend's.
- API: `GET/PUT /api/restream` (`enabled`, `server`, `format`, `encode_format`, `bitrate`, `port`, `mount`, `host`, `host_port`, `username`, `password`, `tls`, `name`, `public`, `eq`).

## Trouble

- **"the server refuses the username or password":** the username is `source` unless the server's owner gave another one.
- **"the address is in use":** another source already sends to that address (mount) on the server.
- **"that is this box":** choose *Icecast on this box* instead of its address.
