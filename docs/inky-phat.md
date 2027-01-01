# Inky pHAT e-paper

The black / white / red Pimoroni Inky pHAT, showing what is playing: both 212x104
generations and the 250x122 one (SSD1608, EEPROM display variant 11); and the 250x122
**four-colour** one with yellow too (JD79661, variant 23). Black-only and black / white /
yellow models are refused. Code:
`backend/services/inky.py` (when to refresh), `inky_panel.py` (probe, commands,
picture). Rules: [gpio-rules.md](gpio-rules.md).

## Tested or not

| Panel | |
|---|---|
| 250x122 black / white / red | used daily |
| 250x122 black / white / red / yellow | **never run on a real one** |
| 212x104, both generations | **never run on a real one** |

The four-colour driver sends the commands and the picture of Pimoroni's own
`inky_jd79661.py`, checked bit for bit by a test, but nobody has seen it on the glass
yet. If you have one, please open an issue on GitHub with what happened, good or bad: a
photo, the output of the probe command below, and the line under the switch in Settings.
Yellow is used for what is yellow in logos and covers, and in the meter pattern.

## Before you fit it

GPIO 17 is an **output** of the panel (BUSY), and it is the pin the Si4705 tuner's
probe drives. A SAFYDO version from before this feature runs that probe at every
start, so **update SAFYDO first, then power off, fit the pHAT, power on**. Coming
from the Si4705 module, also switch FM radio off in Settings and reboot before the
swap: its config.txt block holds GPIO 17 low from boot.

| Panel | Pi | |
|---|---|---|
| BUSY | GPIO 17 (pin 11) | never driven by SAFYDO |
| RST | GPIO 27 (pin 13) | |
| DC | GPIO 22 (pin 15) | |
| MOSI / SCLK / CS | GPIO 10 / 11 / 8 | SPI0, 488 kHz |
| ID EEPROM (later boards) | I2C 0x50 | |

## How it is found

1. GPIO 17 is read with the pull-up, then the pull-down. Nothing holds it: no Inky,
   and nothing has been driven.
2. Something holds it: the panel is reset. BUSY moving with that says it is an
   Inky; its idle level says which generation (high: v1, low: v2). The EEPROM is
   read when there is one, and then decides (the four-colour panel idles high too).
3. Held but never moving: "a board holds GPIO 17", and the owner decides.

## Using it

Settings → Hardware → **Inky pHAT e-paper**. Switching on turns SPI on at once and
at every boot (`SAFYDO INKY` block in config.txt).

- The card: the station's logo in three colours (its initials, or the FM frequency,
  when there is none), name, genre, codec, bitrate and sample rate, and a meter
  pattern of its own per station. **Light** or **Dark**.
- Logos: the original file is never changed. Red, orange and pink become red, the rest
  is cut into black and white, photos become dots, empty margins go. The versions
  (automatic, solid, dots, no red, inverted) are kept next to the originals in
  `/var/lib/audio-player/logos/epaper/`. Station editor → **E-paper logo** (with the
  e-paper on) shows them and takes a picture of your own for the e-paper only; best is
  a PNG of 64x64 or a multiple, in pure black, white and red.
- Files and web links show a picture instead: the cover inside the file, else a
  `cover` / `folder` / `front` / `album` .jpg or .png beside it, or the link's thumbnail
  (its middle square), nearly as high as the panel. Without one: the card with initials.
  `backend/services/cover_art.py` looks for it only while a refresh is being prepared,
  so with the e-paper off no file is read and nothing is downloaded. ffmpeg decodes it at
  low priority with time and memory limits; the newest 12 stay in RAM (`/run`).
- It is redrawn **only when what we listen to changes**: another station, frequency,
  link or file. Playing the same one again draws nothing, also when a file or link now
  comes from a folder or playlist. Song titles never cause a refresh, so they aren't shown. The new source
  must hold for 8 s (FM without a name yet: 25 s), and a minute must have passed since the
  last refresh.
- Files of a folder or playlist change by themselves: at most one refresh every
  3 / 5 / 10 / 30 minutes.
- Stopping shows the idle card after a minute. What is on the glass is remembered, so a
  restart or reboot onto the same station draws nothing. Once a day it is redrawn anyway.
- Measured on the 250x122 red panel: BUSY for 20.1 s per refresh, whatever is drawn. The
  controller plays one fixed waveform for all three colours; it doesn't report when
  black or red is done.
- Switching off clears the glass and frees SPI. After a power cut or shutdown the last
  picture stays: e-paper needs no power to hold it.

Each refresh runs in its own short process, so the drawing library uses no memory
in between. Needs `python3-pil` and `fonts-dejavu-core` (install.sh installs them;
`deploy.sh` without `--full` doesn't).

By hand: `cd /opt/rpi-audio-player && sudo python3 -m backend.services.inky_panel probe`.

Commands and waveforms from [pimoroni/inky](https://github.com/pimoroni/inky) and
[pimoroni/inky-phat](https://github.com/pimoroni/inky-phat) (MIT).
