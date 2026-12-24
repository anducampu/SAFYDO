# HDMI screen

A monitor or TV on the HDMI port can show what is playing, play the sound, or both. Settings → Hardware → **HDMI screen** appears while a screen is connected. Both switches are off by default; with both off the box sends no signal.

| Picture | Sound | The screen gets |
|---|---|---|
| off | off | no signal |
| on | off | station or song, logo or cover, clock, volume, level meter |
| off | on | a black picture with sound (HDMI carries sound only inside a video signal) |
| on | on | both |

## Picture

- Drawn for the screen's resolution. **Automatic** uses the screen's own up to 1920 × 1080; a bigger one (1440p, 4K) gets 1080p. 1080p and 720p can be chosen by hand.
- The resolution is set when the box starts. If it has to change, Settings says so and offers a restart.
- After 10 minutes with nothing playing the signal goes off, so the screen can sleep. It comes back when music plays. With HDMI sound on, the signal stays and the screen shows a clock.
- It only shows: control is in the web page.

## Sound

- One more wired output, by the same rules as the USB sound card ([usb-audio.md](usb-audio.md)): alone, or together with the Bluetooth speaker and the others. Its level and **Test L / R** are in Sound Processing.
- Offered only if the screen says it takes sound. That is no promise of speakers: some screens only have a headphone socket. Listen with Test L / R.
- Alone it runs at 48 kHz / 16 bit, which every screen with sound takes.
- Its own delay (**HDMI**, Sound Processing) lines it up with the Bluetooth speaker and the other wired outputs: raise the output you hear first. Most screens sound late, so HDMI stays at "min" and the others go up.
- A screen that is unplugged stops being an output; the others play on.

## How it works

- `backend/services/hdmi.py` reads the hot-plug pin (`HDMI_HPD_N`) every second, and the screen's description (EDID) through the firmware's mailbox. Some TVs let the pin go when they are switched off: they then count as not connected.
- No full display driver (KMS): it reserves 256 MB of the 512. `scripts/hdmi_screen.py` draws into the firmware's framebuffer with Pillow, as `audio-player-hdmi.service`, which runs only while the picture is on.
- Sound goes through `snd_bcm2835`, loaded when it is first needed.
- Switching something on writes a `SAFYDO HDMI` block to `config.txt`, which keeps the port on so a screen can be connected later. Switching both off removes it.
- API: `GET/PUT /api/hdmi` (`picture`, `sound`, `resolution`, `level_db`). MQTT: `hdmi key=value`.

## Trouble

- **No picture after changing the resolution:** the web page still works; choose another one and restart.
- **A screen that shows nothing but is listed:** check its input, or try 720p.
