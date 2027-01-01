# USB sound card as an output

Plug a USB sound card (DAC, headphone adapter, USB speakers) into either board and
switch it on in **Settings → Hardware → USB sound card**. The section appears while a
card is plugged in. With several cards, choose one there.

## What plays where

| Bluetooth speaker | Wired outputs on | Sound |
|---|---|---|
| none | USB card | the USB card alone, at the stream's own rate and the card's own format |
| connected | USB card | both, in step (**Bluetooth and wired together**, on by default) |
| connected, together off | USB card | the USB card alone |
| any | USB card + Codec Zero line out / speaker | all of them, in step |
| any | USB card + FM transmitter on | the card and the transmitter (FM is about 1 s late by design) |

**Sound Processing** has the card's level, its balance, **Test L / R**, and the two
delays for lining it up with a Bluetooth speaker. The main volume moves everything.

Level and balance use the card's own mixer. Many DACs have none; then only the main
volume sets the level.

## Sample rate and bit depth

**Settings → Hardware** lists every rate and bit depth the card reports. The line below
shows what it runs at now.

- **Auto** (default): each stream at its own rate, at the card's deepest format. Nothing
  is converted, so this is the purest setting.
- **A fixed rate** works while the card plays alone. mpv converts to it (`audio-samplerate`)
  with its own resampler. It adds no detail the stream does not have, and costs CPU:
  on a 3 A+, mpv used 14 % of a core on Auto, 18 % at 96 kHz, 21 % at 192 and 29 % at 384.
- **Together with Bluetooth or another output** one copy feeds them all, so the rate is the
  speaker's (44.1 or 48 kHz). The bit depth still applies.

## Plugging and unplugging

- The card is remembered by its USB id (vendor:product), so another port or a reboot
  does not matter. A different card never takes over by itself: choose it.
- Pulled out while playing: the sound goes to the connected Bluetooth speaker. Without
  one, playback stops, and starts again if the card is back within 10 minutes.

## How it works

- `backend/services/wired.py`: the rules (which cards, which ALSA device). The shell
  side (`mpv_daemon.sh`, `bt_power.sh`) runs the same file. Cards are found through
  `/proc/asound/card*/usbid`; a microphone without a playback device is skipped.
- `backend/services/usb_audio.py`: settings (`usb_audio.*` in `player.yaml`) and the
  card's mixer, set again when the card appears.
- mpv always has one output: `plughw:CARD=…` for a single card, `safydo_multi` next to
  a Bluetooth speaker, or `safydo_wired` for several cards without one. `safydo_wired`
  is the same tap in front of the silent `snd-aloop` card, which only keeps the time.
- `scripts/codec_tap.py` plays the copy to every card in `/run/audio-player/tap_sinks`,
  each with its own drift correction and all at the latency of the slowest. It reads
  the list every second, and a card that fails does not stop the others.
  `/run/audio-player/codec_tap.json` shows each card's latency and underruns.

API: `GET/PUT /api/usb-audio` (`enabled`, `device`, `level_db`, `pan`, `rate` in Hz, `bits`; 0 = auto);
`usb_db` / `usb_pan` in `PUT /api/outputs`. MQTT: `usb_audio key=value…`.

## Tested (2026-12-17, 3 A+)

- A `3302:3381` "HIFI Audio" card: detection after a real re-plug, alone, Test L / R and
  next to a JBL Go 3 (by ear), and rates from 8 to 384 kHz at 16, 24 and 32 bit (muted).
- `safydo_wired` with ALSA's dummy card and the FM tap (a reader instead of the
  transmitter): 45 s at 44.1 kHz, both copies in step, no underruns while playing.
- Not tested yet: pulling the card out while it plays, and next to a Codec Zero.
- Do not simulate an unplug by de-authorising the USB device: this card's firmware then
  hangs (control requests time out, `-110`) until it loses power.
