# SAFYDO — an audio Swiss Army knife for the Raspberry Pi

One small, affordable Raspberry Pi that plays almost any audio you have: internet radio, FM,
YouTube/SoundCloud-style links, your own music, a turntable or a microphone. It records stations
and FM too. It plays on Bluetooth speakers, a USB sound card, an amplifier, a TV, an FM radio or other players
on your network, on several of them together if you like. You control everything from a web page:
no screen, no keyboard, no app to install.

Add-on boards are optional. Fit a supported one and SAFYDO finds most of them by itself:
see [what is supported](#supported-add-ons).

Built for 512 MB boards: about **200 MB in use while playing** a station, with 3–5 % of the
CPU busy (Zero 2 W and 3 A+, Trixie, December 2026). The live-rewind buffer adds what you allow it
in Settings. A page left open in a background tab costs the board nothing: it stops asking after
15 seconds and picks up again when you look at it.

<p align="center">
  <img src="docs/images/safydo-hardware.webp" alt="A Raspberry Pi running SAFYDO with a Blinkt! LED strip lit as a VU meter, a USB Ethernet dongle and a USB music stick attached" width="380">
</p>

<p align="center">
  <em>A whole player: Pi, USB Ethernet dongle, music stick — and the optional Blinkt! LED strip acting as a live VU meter.</em>
</p>

![The SAFYDO web page — a station playing with a stereo VU meter and live-rewind bar, playback with record button, volume, FM radio, sound processing and the Bluetooth codec in use](docs/images/safydo-ui.png)

<sub>[The whole page](docs/images/safydo-ui-full.png) — stations, web links, files and recordings below the fold. Pictures show demo content.</sub>

<p align="center">
  <img src="docs/images/safydo-mobile.png" alt="SAFYDO on a phone: a station playing with its level meter and live-rewind bar, playback, volume and the FM radio panel" width="260">
  &nbsp;
  <img src="docs/images/safydo-settings-stream-out.png" alt="Settings, Stream out tab: sending the original MP3 to two listeners, the address to listen at, codec, bitrate and where to send it" width="520">
</p>
<p align="center">
  <img src="docs/images/safydo-settings-recording.png" alt="Settings, Recording tab: MP3, Opus, FLAC or original format, bitrate, where to save, the folder on the USB drive and an automatic time limit" width="390">
  &nbsp;
  <img src="docs/images/safydo-settings-streams.png" alt="Settings, Streams tab: equal loudness, reconnect, read-ahead cache, refill, timeouts, Bluetooth output buffer and user agent" width="390">
</p>

**Listen to**

- **Internet radio** — a bundled station list, thousands more via Radio Browser and Jamendo. Type a website such as `afc.fm` and SAFYDO finds the stream and the logo
- **Web links and playlists** — YouTube, SoundCloud, Mixcloud, Vimeo, Dailymotion and Rumble, audio only
- **Your own music** — USB sticks and SMB/NFS shares, by file, by whole folder or from your own playlists, with file search
- **FM radio** (optional tuner board) — with full RDS/RBDS
- **Line in and microphone** (optional Codec Zero) — a phone, a mixer or a turntable, with the RIAA curve applied

**Play it on**

- **Bluetooth speakers and headphones** — SBC-XQ, AAC, aptX, aptX-HD or LDAC, the best the speaker offers, from the onboard chip or a USB dongle
- **Wired outputs** — a USB sound card, the Codec Zero's line out and speaker, or an HDMI screen, alone or together with Bluetooth, with delays to line them up
- **Other players** — **Stream out** sends what plays, FM included, to your network or to an Icecast server, in the original or as MP3, Opus, AAC, HE-AAC, Vorbis or FLAC
- **FM receivers** — a wire on one GPIO pin sends stereo FM with RDS. Check your local rules first ([§9](#9-fm-radio-optional))

**Do more with it**

- **Recording** — a station, a live link or FM to MP3, Opus, FLAC or the untouched broadcast, now or on a schedule
- **Live rewind** — up to 45 minutes back on any live stream, then **LIVE** to return
- **Song history** — what the radio and FM played, with time and station, and a heart to keep the songs you like ([§8](#8-recording))
- **Sleep timer and alarms** — wake up to a station, FM, a link or a file, with a backup if it is off the air
- **Sound** — a five-band EQ with presets, equal loudness between stations, a stereo VU meter
- **See and touch** — LED meters, a station card on e-paper, a small LCD with buttons, or a now-playing picture on a TV

**Easy to live with**

- **MQTT control** — Home Assistant (with discovery), Node-RED or any MQTT client, over plain MQTT or TLS
- **Updates, backup and restore** from the page, and one station list kept the same on two boxes
- **Warnings** when the box runs hot, busy or full
- **Survives power loss** — logs on tmpfs, tuned ext4, few SD writes, settings files written atomically
- **Optional web login** — a username and password in front of the whole page, off by default
- **Optional HTTPS** — an encrypted page with the box's own certificate, one switch in Settings

---

## 1. Hardware you need

| | |
|---|---|
| **Board** | Raspberry Pi **Zero 2 W** or **Pi 3 Model A+** (both 512 MB) |
| **SD card** | 8 GB or larger |
| **Power** | A supply that can hold 5 V under load — 2.5 A recommended |
| **Something to listen on** | A Bluetooth speaker or headphones, or one of the wired outputs below |
| **Network** | A **USB Ethernet or WiFi dongle** — see the warning below |
| *Optional* | A USB stick for music and recordings, and any add-on from the list below |

> **About the network dongle.** Both boards share one 2.4 GHz radio between WiFi and Bluetooth, and
> A2DP audio stutters when they compete. The installer therefore disables the onboard WiFi *once a
> USB uplink is already carrying the board* — it will never cut the link you are connected over. A
> USB Ethernet dongle gives the most reliable audio; a USB WiFi dongle also works. On a Pi 3 A+ note
> there is only **one USB-A port**, so a dongle and a music stick need a powered hub.

Other Pi models are not tested. The installer detects the board and refuses to apply tuning it does
not recognise, so it should be safe to try.

### Supported add-ons

None of these is required. **Fit boards with the power off.** Everything is switched on in
**Settings → Hardware** unless noted.

**On the GPIO header** (one board at a time, [why](#header-rules)):

| Board | What it adds | Found by itself |
|---|---|---|
| [uGreen DABBoard](https://ugreen.eu/product/ugreen-dab-board/) | FM radio with RDS ([§9](#9-fm-radio-optional)) | Yes. Switch on, reboot |
| Si4705 module | FM radio with RDS, nothing to download ([§9](#9-fm-radio-optional)) | Yes. Switch on, reboot |
| [Raspberry Pi Codec Zero](https://www.raspberrypi.com/products/codec-zero/) | Line out, small speaker, line in, microphone, a button ([§12](#12-codec-zero-sound-card-optional)) | Yes |
| [Pimoroni Blinkt!](https://shop.pimoroni.com/products/blinkt) | Eight-LED VU meter ([§11](#blinkt)) | No, it can't be detected. One switch |
| [Pimoroni 5x5 RGB Matrix](https://shop.pimoroni.com/products/5x5-rgb-matrix-breakout) | LED meter with four layouts ([§11](#5x5-rgb-matrix)) | Yes |
| [Pimoroni Inky pHAT](https://shop.pimoroni.com/products/inky-phat) | Station card on e-paper ([§11](#inky-phat-e-paper)) | Yes. The red 250x122 is tested; the 212x104 and four-colour ones are supported but untested |
| 16x2 LCD plate with buttons (MCP23017) | Station, song and five buttons ([§11](#lcd-plate-with-buttons)) | Yes |
| A wire on GPIO 4 | FM transmitter ([§9](#fm-transmitter)) | No. One switch |

**On USB and HDMI:**

| Device | What it adds | Found by itself |
|---|---|---|
| USB sound card, DAC or headphone adapter | Wired output ([§12](#usb-sound-card)) | Yes |
| Monitor or TV on HDMI | Now-playing picture, sound or both ([§12](#hdmi-screen)) | Yes |
| USB Bluetooth dongle | Used instead of the onboard chip ([docs](docs/bluetooth-dongle.md)) | Yes. Choose it in Settings → Bluetooth |
| USB Ethernet or WiFi dongle | The network | Yes, nothing to switch on |
| USB stick or drive | Your music and recordings | Yes, nothing to switch on |

## 2. Flash the OS

Use [Raspberry Pi Imager](https://www.raspberrypi.com/software/) with **Raspberry Pi OS Lite,
32-bit**. Desktop images are not supported.

**Either release works on either board.** Bookworm and Trixie are both supported, on both the Zero
2 W and the 3 A+ — the installer detects the board and the OS release as two independent things and
tunes each separately. The board decides the hardware tuning (overclock fragment, USB gadget link,
whether the WiFi radio is dual-band); the OS decides the package handling (BlueZ and bluez-alsa
versions, whether `/tmp` is already tmpfs). Nothing depends on a particular pairing, so pick
whichever release you prefer — Trixie if you want the newer BlueZ, Bookworm if you want the
longer-settled base.

In Imager, open the settings (gear icon) **before writing** and set:

- a **username and password** — modern Pi OS creates *no* default account, and skipping this leaves
  a board that refuses every SSH password
- **Enable SSH**
- your **WiFi network**, so you can reach the board for the first install

## 3. Install

SSH in and run:

```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/anducampu/SAFYDO.git
cd SAFYDO
sudo ./install.sh
sudo reboot
```

That is the whole install. It is idempotent — re-run it any time to update or repair a box.

> **It takes a while.** The Bluetooth HD-codec stack is compiled from source: budget roughly
> **30–45 minutes on a Zero 2 W** and **20–30 on a 3 A+**. The difference is CPU speed, not the OS —
> the AAC encoder has no package on Raspbian armhf on either release, so it is built either way.
> Everything else takes a few minutes. Use `--dry-run` first to see the plan without touching the
> system.

After the reboot, open **`http://safydo.local`** from any machine on the same network. If mDNS does
not resolve, use the board's IP address.

### Install options

```bash
sudo ./install.sh                       # full first-time setup
sudo ./install.sh --dry-run             # print every action, change nothing
sudo ./install.sh --update              # refresh packages and redeploy configs
sudo ./install.sh --no-upgrade          # skip the OS dist-upgrade
sudo ./install.sh --keep-onboard-wifi   # never touch the onboard radio
sudo ./install.sh --help                # all flags
```

Useful environment variables:

| Variable | Effect |
|---|---|
| `SAFYDO_HOSTNAME=name` | mDNS name. Optional — boards that collide now rename themselves (see §14) |
| `SAFYDO_KEEP_SERVICES="a b"` | Units the slimming pass must leave alone |
| `APPLY_OVERCLOCK=1` | Opt into the per-board overclock |
| `PURGE_PRINTING=1` | Remove printing packages instead of just masking them |

## 4. First run — pair a speaker

Everything below is in the web UI; no SSH needed. No Bluetooth speaker? Switch on a wired output in
**Settings → Hardware** and go to step 4.

1. Power on the speaker and put it in **pairing mode**.
2. Open `http://safydo.local` → **Bluetooth** → **Scan**. Classic speakers take 8–16 s to appear, so
   let the scan finish before assuming it failed.
3. Click your speaker → **Pair**. It becomes the default output and reconnects automatically at boot.
4. Pick a station and press play.

The Bluetooth panel shows the negotiated codec and bitrate, so you can confirm you are getting the
best your speaker supports.

> **If pairing does not survive a reboot** — the panel shows `Paired: yes` but `Bonded: no` — the
> stale key is on the *speaker*, not the Pi. Factory-reset the speaker and pair again. Retrying from
> the Pi will not fix it.

## 5. Finding stations

SAFYDO ships with a starter station list, and you can pull in thousands more from two built-in
directories. Both are **off by default** — enable them under **Settings → Sources**, and they appear
as extra tabs in the station browser.

**[Radio Browser](https://www.radio-browser.info/)** — a free, community-maintained directory of
public Icecast/Shoutcast stations. **No API key, no account.** Browse by genre tag, search by name,
or sort by popularity. SAFYDO rotates across several mirrors so one being down does not break
browsing, and it hides streams the directory has already flagged as broken.

**[Jamendo](https://www.jamendo.com/)** — Creative-Commons licensed music from independent artists,
free to stream. This one needs a free `client_id` from
[developer.jamendo.com](https://developer.jamendo.com/) — paste it into **Settings → Sources**. Browse
by genre; tracks stream as MP3.

Anything you find plays immediately, and one tap **saves it into your own station list** so it is
there next time.

### Your own station list

- **Add a station from its website.** In **Add station**, type the station's site (`afc.fm`,
  `radiozu.ro`) instead of a stream URL and press **Find**, or just press **Add station**. SAFYDO reads
  the page, its scripts and its web-player pages, falls back to Radio Browser, and keeps only
  addresses that actually answer as live audio. When a site has several streams you pick one
  (format and bitrate shown).
- **Logos** are looked up automatically when a station is added: the Radio Browser entry, then the
  station site's app icons, large icons and preview image, and pictures
  on the page that name the station, so each channel of a broadcaster gets its own logo. **Edit →
  Pick from website** shows the site's pictures to choose from. **Settings → Sources → Station logos**
  fills in the whole list (or re-checks it). Per station, the editor can search again, take an image
  URL, a pasted or uploaded file, or pasted SVG code. SVGs are cleaned of anything active (scripts,
  event handlers, external links) and served with a locked-down content policy.
- **Favourites**: tap the heart on any row. **Edit** with the Favourites filter on edits only the
  favourites, and saving puts them back in place without touching the rest.
- **Colours**: each station takes its first genre's colour, or one you pick in the editor. The
  whole UI's accent follows the station that is playing.
- **Filter** (next to Favorites): sort by name, genre, bitrate, sample rate, latest or first added, and
  narrow the list by genre, audio codec, bitrate and sample rate. These are read from the stream itself
  when a station is added, and shown on its row.
- **Two SAFYDO boxes, one station list** (Settings → Sources → *Same stations on another SAFYDO*): add,
  edit, hide, move or delete on either box and the other follows, logos included. Favorites can stay
  separate. See [docs/station-sync.md](docs/station-sync.md).
- **Edit** shows each station's number in the list, and an address already in the list is refused.
- **Check stations** (Settings → Sources) opens every station once and lists the ones that don't
  answer, with the reason (timeout, server not found, HTTP 404…), and, for each, Try, **Find
  replacement** (the station's website first, then Radio Browser by closest name), Hide or Delete.
  The same pass stores every station's codec, bitrate and sample rate. **Backup** and **Replace** keep them.

Both providers are plain HTTP clients in `backend/sources/`, so adding another directory means
dropping in one more file.

## 6. Web links and playlists

The **Web links** panel plays the audio of pages from **YouTube, SoundCloud, Mixcloud, Vimeo,
Dailymotion and Rumble**. Paste a link and SAFYDO reads its title, length and thumbnail once; tap it
to play. Under the hood it is [yt-dlp](https://github.com/yt-dlp/yt-dlp) feeding mpv, audio only,
through the same Bluetooth path as everything else.

- **Playlists** — any number, any length. Reorder with the arrows (even while one is playing — the
  change applies at once without interrupting the current track), start from any entry, and turn
  on **shuffle** or **loop** per playlist. Platforms mix freely in one list.
- **Prev / next** appear in Playback whenever there is a queue, including a YouTube or SoundCloud
  playlist link.
- **Vimeo** now refuses anonymous playback. Export `cookies.txt` (Netscape format) from a browser
  where you are signed in — a "cookies.txt" browser extension does it — and upload it under
  **Web links → Accounts → Vimeo**. Only that site's cookies are kept; they stay on the Pi and are
  sent only to that site.
- **Rumble** blocks plain HTTP clients, so SAFYDO plays it with yt-dlp's browser impersonation.

yt-dlp lives in its own venv (`/opt/yt-dlp`) and updates itself weekly, because sites change and the
fixes ship as releases. Details and measurements: [`docs/web-links.md`](docs/web-links.md).

### Your own files: folders and playlists

The **Files** panel browses the USB stick and any SMB/NFS share. Tap a file to play it, or:

- **Play folder** plays every audio file in the folder you are in, in name order. Beside it,
  **random order**, **loop** and **include subfolders**; random and loop also apply at once to the
  folder that is already playing. A random folder starts on a random file and plays every file
  once before it ends (or loops). A whole folder loads in one step: 200 files in about 0.15 s.
- **Search** (the box on the same bar) finds files by name in the folder you are in and every
  folder below it, as you type. Case, accents, `_` and `-` don't matter, and every word you type
  must appear; names that start with it come first. The first search indexes the drive (about a
  third of a second for 1,700 files on a Pi 3 A+), later ones take about 10 ms. Tap a result to
  play it, or add it to a playlist.
- **Add to a playlist**: the icon on each file, or the one on the folder bar for all of the folder's
  files, adds them to an existing playlist or a new one. **Playlists** (the tab beside **Browse**)
  holds them, each with its own **random order** and **loop**. Reorder, remove, rename or start from
  any entry; edits apply to the playing queue without interrupting the track. Files on a drive that
  is not plugged in stay in the list, marked, and are skipped when it plays.
- After a speaker drop or a change of output, a folder or playlist carries on at the same file and
  second. After a reboot it plays again, from the top of the folder or playlist.

**Panel order** (Settings → General) moves FM radio, Stations, Web links and Files up or down the
page, so the source you use most sits at the top. The order is kept on the player, so every phone
and computer shows the same page.

## 7. Live rewind and stream tuning

Every live stream — stations and live links — keeps a rewind buffer in RAM. **Now Playing** shows a
bar over it: drag back to hear what you missed, press **LIVE** to return. Choose how much under
**Settings → General → Live rewind** (off to 45 minutes). The size is measured from what the stream
really costs in memory, so the minutes you pick are the minutes you get, up to a 96 MB cap — the
Settings page tells you when the cap is shorter than asked.

**Settings → Streams** tunes how online streams behave on a flaky network: reconnect attempts
(unlimited by default), the longest wait between reconnects, the read-ahead cache, how much to
refill after a stall (and optionally before the first sound), the connect/read timeout, the user
agent some stations insist on, and the Bluetooth output buffer. Changes apply to the running player,
no restart.

### Equal loudness between stations

Settings → Streams. Each station's loudness is measured in the background (EBU R128) and evened out with one fixed
volume correction per station. No compression, and never raised so far that it could distort. Details:
[`docs/loudness.md`](docs/loudness.md).

### Sleep timer and alarms

**Settings → Utilities.** The **sleep timer** fades the music out, stops it at once or shuts the Pi down after
15 minutes to 2 hours.
**Alarms** wake you with a station, FM, a web link, a file, a playlist or a built-in chime, starting quietly and
rising to the volume you set, once or on chosen days, with snooze. If the station doesn't play, the backup
you picked does, and then the chime, which needs no internet. A Bluetooth speaker that switches itself off
at night can't ring: keep it powered or use a wired output. A fresh Raspberry Pi OS is on London time; the
Alarms list offers your phone's timezone. Details: [`docs/alarms.md`](docs/alarms.md).

## 8. Recording

Press **●** in Playback to record what is playing live — a station, a live web link (a YouTube live,
say) or FM. SAFYDO taps the stream it already receives (nothing is downloaded twice) and encodes it
live, so no large temporary file ever lands on the drive. On-demand links and files cannot be
recorded: the player has already fetched them ahead of what you hear, so the button is greyed out.

- **Formats** (Settings → Recording): **MP3** (128–320 kbps), **Opus** (64–256 kbps), **FLAC**
  (lossless, level 0–8), or **Original** — the broadcast untouched, no re-encode.
- **Where**: a folder of your choice on a USB stick or SSD (`SAFYDO Recordings` unless you pick another).
  With no drive plugged in, recordings go to the main drive, the one Safydo runs from. Pull the drive while recording
  and it goes on there; the part on the drive, up to the last few seconds, is finished when
  the drive is back.
- **Stops by itself** when you change source, after a time limit you choose (4 h by default), or
  when free space runs low. A recording cut short by a restart is kept, not lost.
- **Scheduled** (Settings → Utilities): a station, FM or a live web link at a set time, once or every week. It
  records silently while you listen to something else, and carries on after a dropped connection or a restart.
  Details: [`docs/scheduled-recording.md`](docs/scheduled-recording.md).
- **Recordings** panel: play, download, rename, delete.

**Songs** lists what the radio played, and keeps the ones you tap the heart on:
[`docs/song-history.md`](docs/song-history.md).

**From a phone** — optional, off by default: the box can receive **AirPlay** from an iPhone, iPad or Mac, and
**Spotify Connect** (needs Spotify Premium, uses the unofficial librespot). Switch them on in Settings → General →
Modules; the sound goes through the equalizer and to every output, and a phone can never play louder than the box is
set. See [`docs/airplay-spotify.md`](docs/airplay-spotify.md).

### Stream out

Settings → **Stream out** sends what plays (stations, FM, files, web links, live inputs) to other players, at
`http://safydo.local:8010/live`, to an Icecast on the box, or to another Icecast server. Volume and mute don't change it.

- **Auto** passes on the original without encoding again, which costs almost no processor time. When the next station uses
  another codec, the stream changes with it at the same address; listeners have to connect again at that moment.
- A fixed codec (**MP3, Opus, AAC, HE-AAC, HE-AAC v2, Ogg Vorbis, FLAC**) keeps everyone connected through every change.
- Details: [`docs/restream.md`](docs/restream.md).

### Warnings

When the processor, its temperature, the memory or the room on the main drive passes a limit, an icon appears beside
**Live**. Point at it to see what is wrong and which features use the most, with a way to switch them off. The limits
are in Settings → System, and the warnings can go out over MQTT. Details: [`docs/health.md`](docs/health.md).

### Software update

Settings → System → **Software update** looks for a newer version here on GitHub when you ask it to, shows what is
new, and installs it after you confirm. Stations and settings stay; if the new version doesn't start, the old one is
put back. Details: [`docs/update.md`](docs/update.md).

### Backup and restore

Settings → System → **Backup and restore** saves everything you set up as one zip: stations with logos, web links,
playlists, FM presets, alarms, scheduled recordings, equalizer, MQTT and all settings. Restoring shows what is in the
file first, lets you untick parts, and can be undone. Passwords and account cookies are never in the file, and
boards on the GPIO header are never switched on by it. Details: [`docs/backup.md`](docs/backup.md).

## 9. FM radio (optional)

With an FM tuner on the Pi's header, the **FM radio** panel tunes, seeks and scans the band,
keeps presets, shows RDS/RBDS (station name, radio text, programme type) and signal quality, and
can force mono on a weak signal. FM goes through the same EQ, VU meter, volume and recording as
every other source. Two tuners are supported, one per box (both use the Pi's only I2S port):

- **uGreen DABBoard** — the board's vendor tools cannot be redistributed, so setup downloads them
  from uGreen after you accept their licence. See [`docs/radio.md`](docs/radio.md). DAB+ is not offered yet.
- **Si4705 module** — a small Skyworks Si4705-D60 board on I2C + I2S. SAFYDO drives the chip itself,
  so there is nothing to download: it is detected at start, one switch in Settings → Hardware and a
  reboot. Wiring and details: [`docs/si4705.md`](docs/si4705.md).

### FM transmitter

The other way round: SAFYDO can **send** what it plays as a stereo FM signal with RDS (station
name and "Station: Title" as radio text) from GPIO 4, so an old hi-fi tuner or any radio with an
antenna input becomes another speaker. It needs no board, only a wire, and plays alongside the
Bluetooth speaker or on its own. Frequency, power, pre-emphasis, stereo, limiter and RDS are set
in a **FM TX** tab under Settings; the signal is clean (THD+N about −63 dB, measured on both
audio paths). It is offered only when nothing else is on the GPIO header, and power starts at
the minimum. It uses [txengine](https://github.com/miegl/txengine) (GPL-3.0).

The FM signal has its own **Input volume** in the FM TX tab. While the transmitter is on, the main
volume slider sets only the speaker and the wired outputs (on each one's own volume control), so
turning the room down never turns the broadcast down.

> **Transmitting on FM without a licence is illegal in most countries, at any power.** The pin
> puts out a square wave with harmonics in protected bands. Use it through a low-pass filter, by
> cable into a receiver with an attenuator, and only where your rules allow it. SAFYDO asks you
> to accept a notice before the first start. Details: [`docs/fm-tx.md`](docs/fm-tx.md).

## 10. What the installer changes

It modifies the OS, so it is worth knowing what it does. All of it is reversible and none of it is
hidden — read `install.sh`, or run `--dry-run`.

- **Upgrades the OS** on every run (`--no-upgrade` opts out)
- **Installs** bluez, mpv, ffmpeg, nginx, avahi, python3-fastapi/uvicorn/pydantic, ntfs-3g, exfatprogs, udisks2 and friends
- **Puts yt-dlp in a venv** at `/opt/yt-dlp` (with `curl_cffi` for Rumble), and a weekly update timer
- **Builds bluez-alsa from source** into `/usr/local` for the HD codecs Debian's package omits
- **Disables background services** that cost RAM or wake the SD card: apt-daily timers, man-db, e2scrub, ModemManager, cloud-init, printing, the desktop-only `mpris-proxy` Bluetooth bridge, and the idle NFS helpers (`rpcbind` stays socket-activated for NFSv3 shares). All `disable`, never `mask`, so it stays reversible; exempt any unit with `SAFYDO_KEEP_SERVICES`
- **Tunes boot and kernel** — `gpu_mem=16`, network buffers, tmpfs for logs and `/tmp`. Fragments live in `docs/os-tuning/` so you can read exactly what is applied
- **Keeps swap in compressed RAM (zram), never on the SD card.** On Trixie it switches Raspberry Pi OS's swap from `zram+file`, which writes idle pages into a swap file on the card every day, to zram only. On Bookworm it replaces `dphys-swapfile`. `SWAP_POLICY=keep` leaves the image's setup alone
- **Runs mpv lean** — on jemalloc, so a long stream's cache goes back to the system when you change station (`MPV_JEMALLOC=0` opts out), with no terminal status line and no screen-only scripts
- **Takes the onboard WiFi out of use**, so the chip works for Bluetooth only, under the safety rule in §1. The driver still loads with its radio blocked: Bluetooth is steadier that way
- **Installs systemd units** for the backend, player, Bluetooth auto-connect and USB automount

## 11. LED VU meters and e-paper (optional)

Two LED boards, an e-paper display and an LCD plate with buttons can show the music, one at a time. Which boards may sit on the header together is
decided by one set of safety rules (below), checked in the backend for every switch.

### Blinkt!

A [Pimoroni Blinkt!](https://shop.pimoroni.com/products/blinkt) — eight RGB LEDs on a 2x20 header —
turns the player into something you can read across a room. SAFYDO drives it as a **centre-out
stereo VU meter**: the middle LEDs light first and the bar grows outward with the music, green
through amber as it gets loud. That is the strip you can see lit in the photo above.

It presses straight onto the GPIO header — no soldering, no extra wiring, and it does not block the
USB or HDMI ports. SAFYDO uses GPIO 23/24 via `lgpio`, which the installer sets up for you.

It is **off by default**. Turn it on in the web UI under **Settings → Hardware**, where you can also
set brightness (1–100%). With no Blinkt! attached, nothing happens and nothing breaks. The Blinkt!
and the FM board share GPIO 23, so it is one or the other.

### 5x5 RGB matrix

The [Pimoroni 5x5 RGB Matrix](https://shop.pimoroni.com/products/5x5-rgb-matrix-breakout) breakout
(25 RGB LEDs) sits straight on header pins 1–9. **Fit it with the power off, on 3.3 V (pin 1) — never
5 V.** SAFYDO finds it by itself at every start (a read-only check at I2C 0x74), and **Settings →
Hardware → 5x5 RGB matrix** switches it on with no reboot. Four layouts, chosen live:

- **Stereo bars** — left and right, green to red, with peak dots that hold
- **5-band mono** — five frequency bands from 80 Hz to 6 kHz, bass on the left
- **Level history** — the level scrolling across the matrix
- **Centre pulse** — rings from the centre, left half and right half per channel

Plus brightness and a **turn** setting (0/90/180/270°) for however the board is mounted. Its power
draw is capped in software whatever the brightness. The band analysis runs only while the 5-band
layout is chosen (about 8% of one core on a Pi 3 A+). Details: [`docs/rgb-matrix.md`](docs/rgb-matrix.md).

### Inky pHAT e-paper

A black, white and red [Pimoroni Inky pHAT](https://shop.pimoroni.com/products/inky-phat) becomes a
station card: the logo, the name, genre, codec, bitrate and sample rate, and a meter pattern of its
own for every station, in a light or a dark style. **Update SAFYDO first, then fit it with the power
off.** It is found at every start; **Settings → Hardware → Inky pHAT e-paper** switches it on.

A refresh takes about 20 seconds, so the card is redrawn **only when what you listen to changes**,
never for a song title. Zapping draws only the station you stay on, and a reboot onto the same
station draws nothing.

Music files show their cover art and web links their thumbnail, when they have one; SAFYDO looks for it
only while the e-paper is on.

Logos are redrawn in the panel's three colours, with the originals kept as they are. If one doesn't
come out well, **Edit → E-paper logo** shows five versions to pick from, or takes a picture of your
own for the e-paper only. Tested on the red 250x122 panel. **Supported but never tried on a real one:** both 212x104
generations and the four-colour pHAT with yellow. If you have one, please
[tell us how it went](https://github.com/anducampu/SAFYDO/issues).
Details: [`docs/inky-phat.md`](docs/inky-phat.md).

### LCD plate with buttons

The generic "I2C 16x2 LCD Pi Plate with KeyPad and RGB LED" (MCP23017, a copy of Adafruit's) shows
the station and the song, and its five buttons work without a phone: **Up / Down** change the volume,
**Left / Right** go to the next station, track or file, whichever is playing, and **Select**
pauses. Select twice shows the box's address; holding it sets the sleep timer. The LED shows the
state or the sound level. Fit it with the power off; **Settings → Hardware → LCD plate with buttons**
switches it on. Details: [`docs/lcd-plate.md`](docs/lcd-plate.md).

### Header rules

Every supported board declares the pins it touches as fitted, its I2C address, whether it covers the
header and what it draws from 3.3 V. Two boards may be on together only when none of them must run
alone, neither covers the header, they share no pin (I2C devices at different addresses excepted)
and their power fits. A board that answered on the header always wins over one you only say is
there, and a new board runs alone until it has been reviewed. Today that means one board at a time:
the matrix's INT pin sits on GPIO 4, the FM transmitter's pin, so even those two can't share.
Settings → Hardware lists the rules; [`docs/gpio-rules.md`](docs/gpio-rules.md) explains how to add a board.

## 12. Codec Zero sound card (optional)

A [Raspberry Pi Codec Zero](https://www.raspberrypi.com/products/codec-zero/) adds wired sound:
a stereo **line out** for an amplifier or powered speakers, a 1.2 W **speaker** output for a small
passive speaker, and **line in** and the onboard **microphone** as sources. Each is off until you
switch it on in **Settings → Hardware**, each with its own level.

With a Bluetooth speaker connected, the wired outputs play **alongside** it, with a delay setting
so both line up (Bluetooth speakers lag a little). **Sound Processing** sets each output's level
and balance, and **Test L/R** checks the line-out wiring. The board's button and LEDs can be mapped
to actions (play/pause, next station, mute, ...).

**Line in** has three source types, each with its own remembered level: **Line** (a CD player,
DAC, mixer or phono preamp), **Phone** (a headphone output) and **Turntable** (a record player
wired straight in, with the RIAA curve applied and a rumble filter). While a live input plays, the
**Live inputs** panel shows its level as it arrives: stereo bars for line in, one bar for the mic,
a clipping lamp and a "No signal" warning, even with the speakers muted. **AGC**, the codec's own
automatic level control, can raise a quiet source and tame a loud one, per input.

The board has **no line jacks**. Line in and line out are two rows of four pads (P1 and P2), for
sockets you solder on. The pinout and the wiring check are in [`docs/codec-zero.md`](docs/codec-zero.md).
Like the FM board, it takes the GPIO header, so it is one HAT at a time.

### USB sound card

Any USB DAC, headphone adapter or USB speaker the Linux audio driver supports works as an output on
both boards. Plug it in, then switch it on in **Settings → Hardware → USB sound card**. It plays by
itself, or together with a connected Bluetooth speaker, the Codec Zero and the FM transmitter, with
its own level and balance in **Sound Processing** (if the card has a volume control). You can fix its
sample rate and bit depth, or leave them on Auto to play every stream at its own rate. Details:
[`docs/usb-audio.md`](docs/usb-audio.md).

### HDMI screen

Connect a monitor or TV and **Settings → Hardware → HDMI screen** offers two switches, both off by
default. **Picture** shows what is playing: station and song, logo or cover, clock, volume and a
stereo level meter, sized for the screen (up to 1080p; a 4K screen gets 1080p). **Sound** plays
through the screen's speakers, alone or together with the Bluetooth speaker and the other outputs.
The screen may sleep after 10 minutes without music. No desktop and no display driver, so it stays
light. Details: [`docs/hdmi.md`](docs/hdmi.md).

## 13. MQTT control (optional)

Switch on **MQTT control** in **Settings → General** and an **MQTT** tab appears. Point it at your
broker over TCP or WebSockets, plain or **TLS** (verified, with your own CA if you have one, and a
client certificate if the broker asks), with a username and password. SAFYDO then publishes its
state and takes commands under `safydo/<hostname>`:

```sh
mosquitto_pub -h broker -t safydo/safydo/cmd -m 'play_stream jazz'   # a station by name
mosquitto_pub -h broker -t safydo/safydo/cmd/volume -m 40
mosquitto_sub -h broker -t 'safydo/safydo/state/#' -v                # state, volume, title, ...
```

State is published when it changes. Position and duration, which move every second, are only
sent with the periodic status (every *status interval*). Commands and state can be JSON, plain
text or CSV. Playback, stations, volume, EQ, outputs, FM,
Bluetooth and recording are all covered, and each group can be switched off. Reboot/shutdown and
raw API access are off by default. The topics, every command and a Home Assistant example are in
[`docs/mqtt.md`](docs/mqtt.md).

## 14. Configuration

`config/player.yaml` holds the runtime settings — volume, EQ, auto-reconnect strategy, stream
tuning, recording, LED toggle, station-source plugins. Almost all of it is editable from the UI's
**Settings** (General, Streams, Recording, Bluetooth, Hardware, Sources, System). Stations live in
`config/streams.json` and can be added, edited or bulk-replaced from the UI.

- **Rename the box** under Settings → General → Hostname. The name is checked (a–z, 0–9 and `-`,
  up to 63 characters) and refused if another device on the network already answers it; the page
  then lives at the new `name.local`.
- **Modules** under Settings → General switch off panels you do not use — Web links, Files,
  Recordings. None of them runs anything while idle, so this mostly tidies the page.
- **Web login** under Settings → System puts a username and password (HTTP basic auth, checked by
  nginx) in front of the page, its controls, the live status and the setup page. Turned on without a
  password it uses `safydo` / `safydo` and keeps warning until you change it; the password is stored
  only as a SHA-512 hash. Requests from the board itself are exempt. Over plain HTTP this
  keeps people out but does not encrypt anything; add HTTPS for that. Locked out? Over SSH:
  `sudo /opt/rpi-audio-player/scripts/web_auth.sh disable`
- **HTTPS** under Settings → System encrypts the page and that password. The box makes its own
  certificate authority, limited to `.local` names and private addresses. Install its certificate once
  on each device (the steps are in Settings) and the browser shows no warning. With the web login on,
  browsers are sent to HTTPS; otherwise plain HTTP keeps working next to it. Details: `docs/https.md`
- **Settings → System** also shows CPU, temperature, RAM and disk use (read only while that tab is
  open). Your settings survive re-running the installer and every deploy.

### Swapping the network adapter

The uplink is always a USB dongle (the onboard radio is off so Bluetooth owns
2.4 GHz), so swapping ethernet for WiFi is a normal thing to do. Adapters are
hot-swappable and the box keeps itself tidy:

- **WiFi dongle in** — the WiFi radio is switched on and a saved network is joined
  automatically. Profiles are not tied to an adapter, so a network learned on one
  dongle works on the next.
- **WiFi dongle out** — with no wireless adapter left, the radio is switched off
  rather than left scanning for hardware that is gone.
- **Either way** — route metrics are re-evaluated, so wired still beats wireless
  whenever both are present.

A WiFi dongle can be pulled and plugged back in while the box runs: it is back on its
network in seconds, no restart needed.

If the box has **no uplink and no known network**, it raises its own setup access
point — **`Safydo`** at `192.168.4.1` — so you can join a new WiFi from a phone.
This is **on by default**, because on a fresh board it is the only way in without
a serial cable. It needs a wireless adapter to host the AP, so an ethernet-only
box never raises one. With a single WiFi adapter the hotspot can't see your network
come back (after a router restart, say), so a hotspot the box raised itself steps aside
now and then — after 3 minutes, then 6, 12, at most every 15 — to try the saved WiFi,
but never while a phone is connected to it. Disable it with `captive_portal_enabled: false` in
`config/player.yaml`, or start it by hand:

```bash
sudo /opt/rpi-audio-player/scripts/captive_portal.sh start
```

It waits for several consecutive checks before acting, so a slow DHCP lease or a
dongle still enumerating never triggers it, and it stands down by itself once a
real uplink appears.

The setup page **lists the networks it can see**, with signal strength and a lock
for secured ones, so you pick yours instead of typing its name from memory —
"Other network…" is still there for a hidden SSID. Picking an open network does
not ask for a password.

> The list is a snapshot taken **just before the AP started**, and the page says
> so. A board with one radio cannot broadcast the setup network and scan for other
> networks at the same time, so refreshing while the AP is up re-reads that
> snapshot rather than sweeping again. If a network you expect is missing, it was
> not on the air at that moment — type it in.

> The setup AP is **open** (no passphrase), like most first-run provisioning
> networks — you cannot type a password into a box you have not configured yet.
> It exists only while the board has no uplink, and anyone joining it reaches the
> setup page, so bring the board online rather than leaving it advertising.

> **On radio interference.** Bluetooth on these boards is wired to the UART, not
> USB, so a USB WiFi dongle does not compete with audio for USB bandwidth. What
> can still bite is 2.4 GHz coexistence — much weaker than the onboard radio,
> which shared a die and an antenna with Bluetooth, but not zero. A **5 GHz-capable
> dongle avoids the question entirely** and is the one to buy if you plan to run
> on WiFi. Wired remains the most reliable.

### Running more than one board

Two SAFYDO boxes on one network would both want `safydo.local`. Rather than letting avahi break the
tie with a counter — which assigns `safydo-2.local` in whatever order the boards happen to boot, so
the same box changes name between reboots — a newly connected box detects that the name is taken and
claims one derived from its own address instead:

```
first box   ->  safydo.local
second box  ->  safydo-119.local     (10.0.0.119)
```

The suffix is the last octet of the box's own IP, which is unique within a subnet, so two boards can
never pick the same name. This runs at boot, and only when a conflict is actually detected — a box
alone on the network always keeps the plain name. A name you chose yourself — in Settings → General,
or `SAFYDO_HOSTNAME=kitchen` at install — is never overridden.

Check what a box thinks at any time:

```bash
sudo /opt/rpi-audio-player/scripts/hostname_conflict.sh status
```

> **The DHCP caveat.** The suffix follows the IP, so if the lease changes, the name changes with it.
> For a box you want to bookmark, give it a **DHCP reservation** on your router, or name it explicitly
> with `SAFYDO_HOSTNAME=` at install time. The automatic suffix is there to stop collisions, not to be
> a stable address.

The UI has **no authentication** — it assumes a trusted home LAN, and it binds to the LAN rather than
the internet. **Do not port-forward it.**

There is an optional token guard on mutating endpoints, but it is **inert until you enable it**: the
backend only checks `X-Safydo-Token` when `PLAYER_API_TOKEN` is set in its environment. Sending the
header without that is not protection. To turn it on:

```bash
sudo systemctl edit audio-player-backend    # [Service] Environment=PLAYER_API_TOKEN=<secret>
sudo systemctl restart audio-player-backend
```

Until then every mutating endpoint — including shutdown and Bluetooth pairing — is open to anyone on
the network.

## 15. Development

The Pi has no Node toolchain — a 512 MB board cannot run a Vite build — so **`frontend/dist/` is
committed** and a clone installs a ready-built UI. Rebuild it on a dev machine:

```bash
cd frontend && npm install && npm run build
```

Deploy a working tree to a running board:

```bash
PI_HOST=<pi-ip> ./scripts/deploy.sh --build
```

A deploy that interrupts playback starts the same station, link, playlist or FM frequency again
when it finishes. A paused or stopped player is left alone.

Live UI development against a real board:

```bash
SAFYDO_DEV_HOST=<pi-ip> npm run dev
```

## 16. Troubleshooting

| Symptom | Start here |
|---|---|
| Install finished but the UI is blank | Re-run the installer; it prints `INSTALL INCOMPLETE` and what is missing |
| No sound, "no Bluetooth speaker connected" | Speaker off or unpaired — pair it in the UI |
| Pairing lost on every reboot | Factory-reset the speaker (see §4) |
| Audio stutters | You are probably on the onboard 2.4 GHz WiFi — add a USB dongle |
| Locked out after WiFi was disabled | `sudo scripts/wifi_onboard.sh enable`, or the recovery routes in `docs/usb-dev-link.md` |
| The browser says the box's certificate isn't trusted | Install it on that device: Settings → System → HTTPS → Download certificate |
| Forgot the web login | Over SSH: `sudo /opt/rpi-audio-player/scripts/web_auth.sh disable` |
| Music stops, Bluetooth "connected" but silent | The onboard Bluetooth controller stopped answering (see Known limitations). The box notices within seconds, power-cycles the chip and reconnects the speaker; the music plays on after about 40 s. On boards where that is not possible, a reboot recovers it; the BT watchdog can do that for you (Settings → Bluetooth) |

On-device diagnostics: `sudo /opt/rpi-audio-player/scripts/diag.sh`

More detail lives in `docs/`: a guide for each feature, the `phase*.md` files for the base system, and
`porting-pi3aplus.md` documents the board and OS differences.

## 17. Status

Working and in daily use on both supported boards, which get every feature (December 2026, Trixie).

- The Codec Zero, the RGB matrix, the e-paper, the LCD plate, the USB Bluetooth dongle and the HDMI screen were tested on
  the 3 A+, the FM tuners one on each board
- The four-colour and the 212x104 Inky pHAT are supported but were never tried on a real panel
- The Bookworm path is built for (older mpv, ffmpeg and paho-mqtt are handled) but no longer re-tested

Known limitations:

- Some speakers advertise **SBC only** — SAFYDO then negotiates SBC-XQ (~570 kbps), which is the best
  that hardware can do
- The WiFi setup hotspot needs a **USB WiFi dongle**: the onboard radio is kept for Bluetooth only.
  With no dongle there is no hotspot, and the box is expected to be on ethernet
- **The onboard Bluetooth controller can stop answering** after long A2DP sessions (`hardware error
  0x00` / `command tx timeout` in the kernel log), on more than one Pi model and on every kernel,
  BlueZ and audio stack tried, including other people's
  ([bluez/bluez#937](https://github.com/bluez/bluez/issues/937)). There is no upstream fix. SAFYDO
  keeps the controller's work low while streaming, recovers it by power-cycling the chip where the
  board allows it (the music is back after about 40 s), and can reboot itself otherwise (at most 3 times a day). A USB Bluetooth dongle can be used instead (Settings → Bluetooth → Adapter, [docs](docs/bluetooth-dongle.md)). An experiment you can try:
  `sudo scripts/bt_uart_speed.sh set 2400000` slows the Pi-to-chip serial link (no effect on sound
  quality) and takes effect after a reboot. `reset` undoes it. On the 3 A+ the first run lasted
  nearly 4 hours against 20 minutes to 2 hours before, then failed anyway: too early to call
- AAC is denylisted for a few devices whose firmware stalls when switching codecs
- Web-link sites change without notice; when one breaks, the weekly yt-dlp update usually fixes it.
  Vimeo needs your account cookies, which expire when you log out in the browser
- On Bookworm, ffmpeg 5.1 cannot cap reconnect attempts (always unlimited)

## License

GPLv3 — see [LICENSE](LICENSE). Contributions welcome.
