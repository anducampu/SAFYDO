# Raspberry Pi Codec Zero

The [Codec Zero](https://www.raspberrypi.com/products/codec-zero/) (also sold as
the IQaudIO Pi-CodecZero) is a DA7213 codec on the 40-pin header. Its ID EEPROM
makes the firmware load the driver by itself: it shows up as the ALSA card
`IQaudIOCODEC`. SAFYDO finds the card by its codec (`da7213` in
`/proc/asound/card*/pcm0p/info`), not by name. Being a HAT, it takes the header:
FM TX and the Blinkt are refused while it is fitted (one GPIO feature at a time).

## Four features, each off until switched on

Settings → Hardware → **Codec Zero**. Every switch has its own level, in dB:

| Feature | What it is | Level (default) |
|---|---|---|
| Line out | AUX OUT, pads P2, stereo (the codec's headphone driver) | -57..+6 dB (-8) |
| Speaker | onboard 1.2 W mono amplifier, for a small passive speaker | -48..+15 dB (0) |
| Line in | AUX IN, pads P1, as a source | -52.5..+12 dB (-3) |
| Microphone | onboard MEMS mic, as a source | -6..+36 dB (+24) |

The defaults are Raspberry Pi's own, from the state files in
[raspberrypi/Pi-Codec](https://github.com/raspberrypi/Pi-Codec). They are stored
under `codec_zero:` in `player.yaml`, so a deploy keeps them.

### Wiring: AUX IN (P1) and AUX OUT (P2)

The board has **no line jacks**. Line in and line out are two rows of 4 pads
for your own sockets (3.5 mm or RCA). The 3.5 mm jack on the board is the
electret mic (Mic1). P1 is on the left edge (AUX IN), P2 on the right edge
next to the LEDs (AUX OUT). Pin 1 is the **square** pad (top, by D2 on P2).

| Pin | Signal | 3.5 mm stereo jack | RCA |
|---|---|---|---|
| 1 (square) | Left | Tip | left centre |
| 2 | Ground | Sleeve | left shield |
| 3 | Right | Ring | right centre |
| 4 | Ground | Sleeve | right shield |

Source: Raspberry Pi's [audio documentation](https://www.raspberrypi.com/documentation/accessories/audio.html)
("P1: AUX IN, P2: AUX OUT … Pin 1 is square", with a labelled close-up of P1).
P2 uses the same order, verified on the board 2026-12-14. To check a board with
a meter, Pi off: pads 2 and 4 beep to GND (header pin 6), pads 1 and 3 don't.

### Outputs

Line out and speaker are switched on in Settings -> Hardware. Where the sound
goes then (mpv_daemon.sh picks at start; `backend/services/outputs.py` checks every
second and moves the running mpv by setting `audio-device`, which reopens the
output by itself: no restart. An extra `ao-reload` opened it twice in a row and
is only sent when the output failed outright. A speaker that leaves: at once
(~1 s of silence on the wired side). One that joins: only after its bluealsa PCM
has been there 8 s (`JOIN_SETTLE_S`; Connected alone is not A2DP up). Joined 4 s
after a speaker-side connect, the two sides stayed out of step until the stream
was restarted; the wired side plays on while the speaker settles):

| Bluetooth speaker | Wired output on | mpv plays to |
|---|---|---|
| connected | yes, `outputs.together` on (default) | `alsa/safydo_multi:DEV=<mac>,BTDELAY=<s>`: the speaker, plus a copy to the Codec Zero |
| not connected, or together off | yes | `alsa/plughw:CARD=IQaudIOCODEC,DEV=0`, the Codec Zero alone |
| connected | no | the speaker alone, as before |

**Together.** `config/alsa/51-safydo-multi.conf` is ALSA's `file` plugin in front
of the speaker, the same mechanism as the FM TX tap: mpv keeps one output, and
`scripts/codec_tap.py` gets every sample on stdin and plays it to the Codec Zero
(libasound through ctypes, non-blocking, 30 ms device buffer). Needs the `cmt`
LADSPA package (install.sh); without it the wired side plays alone.

**Timing: the copy arrives late, not early.** The file plugin holds back one whole
slave buffer (mpv's `alsa-buffer-time`, 0.5 s) and writes only what goes past it,
in mpv's own lumps of ~125 ms (`alsa-periods` does not change them). Measured: a
marker reached the relay **625 ms** after mpv wrote it, about when bluealsa sends
the same audio to the radio. So the wired side can only follow: its lowest
latency (`floor_ms` in `/run/audio-player/codec_tap.json`) is the 90th-percentile
lump of the last 30 s + the device buffer + 15 ms, +15 ms per recent underrun:
~170 ms here. Three delays (Sound Processing, in 5 ms steps):
- **Wired** (`outputs.wired_delay_ms`, 0-2000, default 0 = the floor): the relay
  keeps the latency of the newest frame at max(this, floor) (median over 10 s of
  the per-second peaks, 4 ms dead band; small errors by dropping or repeating
  single frames, at most 1 in 200; past 120 ms, or on a new delay, one jump).
- **HDMI** (`outputs.hdmi_delay_ms`): the same for an HDMI screen. Screens add a
  delay of their own that nobody can read out, so HDMI usually stays at its lowest
  and the others are raised. Shown beside Wired without a speaker too.
  Several wired cards: the first that isn't HDMI leads, the others are held
  against it within 1 ms (two latencies read at the same moment; the lumps cancel).
- **Bluetooth** (`outputs.bt_delay_ms`, 0-500): for a speaker faster than that
  floor. A LADSPA delay line (cmt `delay_1s`, one per channel) after the tap, in
  front of the speaker only; it is part of the device name, so a change is an
  `ao-reload` (a short gap).
The first ear test (650-850 ms "wired first / JBL first") was taken while the
relay chased a drifting latency, so it does not hold; the default is now 0/0 and
both are set by ear. No clock drift was measurable between the two outputs over
40 s; the relay costs ~4 % of a core and 15 MB. A Bluetooth stall longer than the
wired latency empties the relay: the wired side goes quiet and starts again in
step (`underruns`).

**ALSA gotcha.** The delay line must sit in front of the raw `type bluealsa` PCM
behind its own plug. Through `bluealsa:DEV=...` (itself a plug) after the file
plugin, hw_params failed: alsa-lib asserts in `snd_pcm_hw_param_get_min` and mpv
aborted. The plug in front keeps mpv's float (the delay line works in float);
ALSA's file plugin labels float as WAV "PCM, 32 bit", so the relay is told
`--float`.

**LEDs.** Green (GPIO 23) while the line out is on, red (GPIO 24) while the
speaker is on (`backend/services/codec_leds.py`, switch `codec_zero.leds`,
default on). Brightness = main volume x the output's level within its range,
squared for the eye, 4 % minimum; 3 % while muted. lgpio software PWM at 120 Hz,
a plain level when fully off or on (~1.75 % CPU for both pins at 200 Hz measured).
`codec_zero.led_brightness` (5-100 %, Settings -> Hardware -> Max) caps both,
for a dark room. The pins are the Blinkt's; the Codec Zero's ID EEPROM already
keeps the Blinkt from being offered.

**Button** (GPIO 27, pulled up: pressed = low). lgpio alert with a 10 ms
debounce; the worker tells a press, a double press (second within 0.35 s) and a
hold (fired at 0.8 s, while still held). Each maps to an action in Settings ->
Hardware (`codec_zero.button_single|double|long`, default play/pause, next
favourite, mute all): play/pause, next/previous station, next favourite, mute,
volume +-5, Bluetooth on/off, Bluetooth with wired on/off, line out, speaker,
line in or mic (switch on and play / stop and switch off), LEDs, safe shutdown.
Executed by `main.py _button_action`, logged as `codec button: <action>`.

**Line out channel test** (Test L / R in Sound Processing, `POST
/api/outputs/test`): mpv plays a 440 Hz tone on the left for 1.5 s, then 660 Hz
on the right, with the line out stereo and centred for the moment (DAC Mono off,
no balance), then the saved mixer and what was playing come back. Both tones in
both speakers = the wiring or the speakers sum the channels (P2 wired in the
wrong order, a plug not fully in, a mono TS cable), not the settings. Seen
2026-12-14: a Ground pad wired as a signal put one channel on the amp's ground,
so both tones came from both speakers while the DA7213 registers were clean
stereo. Rewired as below: stereo and pan correct (user-verified).

**Mute all.** The speaker icon left of the main volume: mpv's `mute`, upstream of
every output (`PUT /api/mute {muted}`, `player.muted` in status). Kept in the
backend, so an mpv restart does not unmute.

**Levels.** With a wired output on, the main volume is mpv's own and moves every
output (`outputs.wired_volume`, kept apart from `audio.volume`, which holds the
speaker's own level while it follows the speaker). Each output then has its own,
in **Sound Processing** on the main page:

- Bluetooth: **Volume** is the speaker's own (AVRCP), shown only while it plays
  next to a wired output (alone, the main volume already is that). **Pan** is
  bluealsa's per-channel software volume (`org.bluealsa.PCM1.Volume`, left in the
  high byte), which needs `SoftVolume: true` (bluealsa without `--a2dp-volume`).
  A level v reads as 10 log2(v/127) dB, so pan -50 puts the right side at 84
  (-6 dB). Every new transport starts at 127/127: the 3 s check puts it back.
- Line out: **Level** is the headphone driver (-57..+6 dB). **Pan** is on its own
  L/R gains (`line_out_pan`), so it costs nothing and does not touch the others.
- Speaker: **Level** (-48..+15 dB). No pan: it is mono. **Plays** L + R (default,
  `DAC Mono`), Left (the right DAC fed from the left input) or Right. The DA7213
  feeds its speaker amplifier from the right output mixer only, and the line out
  shares the same DACs. With the line out on as well, a separate choice applies
  (`speaker_channel_line_out`, default Right): Right keeps the line out stereo;
  L + R or Left make the line out mono too (the UI says so).

Balance is linear in amplitude: the far side fades to silence at +-100, the near
side stays at full level.

### Inputs

**Line in** and **Microphone** are sources, like the FM tuner. A **Live inputs**
panel on the main page has a button for each one that is switched on. The audio
goes arecord → `/run/audio-player/codec.fifo` → mpv as raw S16 48 kHz
(`audio-player-codec-capture.service`, `scripts/codec_capture.sh`). The codec
records only S24/S32, so the capture goes through `plughw`. An input is routed
into the ADC only while it is the one playing, so an idle input adds no noise.
Any other source, and Stop, end it. It plays to whichever output is in use
(Bluetooth or the Codec Zero), and it can be recorded like FM.

DC blocking: the mic's bias drifts below 1 Hz at about -34 dBFS, which the ADC's
lowest high-pass (Fs/24000, 2 Hz) leaves in. The mic uses Fs/3000 (16 Hz):
measured, DC -0.019 → -0.0007, room noise about -50 dBFS. Line in keeps 2 Hz,
so it loses no bass.

Playing the microphone through a speaker near it can howl. The Hardware card
warns when the mic and a wired output are both on.

### Line in: source type

Line in has three source types, picked in Settings → Hardware or in the Live
inputs panel while it plays. Each type remembers its own level
(`line_in_db_line`, `line_in_db_phone`, `line_in_db_phono`). `line_in_db` in
the API is the level of the type in use. The levels below are starting points.

| Type (`line_in_type`) | For | Input mixer | High-pass | Filter | Level |
|---|---|---|---|---|---|
| `line` | CD player, DAC, mixer, phono preamp | -4.5 dB | 2 Hz | — | -51 dB |
| `phone` | a phone's or laptop's headphone out | -4.5 dB | 2 Hz | — | -45 dB |
| `phono` | a turntable straight in (magnetic cartridge) | +6 dB | 16 Hz (rumble) | RIAA | -15 dB |

Why the levels sit so low: this input is very sensitive. Measured on the 3 A+,
a phone at full volume peaked at -2 dBFS with Aux at -48 dB and the mixer at
+6 dB, which was Raspberry Pi's AUX IN preset with the level turned right
down. With the phone paused, the floor was about -86 dBFS RMS at every Aux
and mixer setting, and with the Aux amp off. So a low Aux level adds no hiss.
Below index 17 (-52.5 dB) the Aux amp is nearly off, about 27 dB lower, not
the -54 dB the driver reports, so there is nothing usable below that. With
the mixer at -4.5 dB instead of +6, line and phone get 10.5 dB more Aux
before that floor.

**RIAA** (`riaa_filter()`) is a single biquad that `CodecZero` puts in front of
the EQ (`eq.pre_filters`), only while a turntable plays. The poles and the 318
µs zero are matched, and a second zero is placed to hold the top octave. It
is 0 dB at 1 kHz, +19.3 dB at 20 Hz, -13.9 at 10 kHz and -19.4 at 20 kHz:
within 0.35 dB of the curve from 20 Hz to 20 kHz at 44.1 and 48 kHz (measured
with ffmpeg). ffmpeg's own `aemphasis=type=riaa` was 10 dB low at 20 kHz. The
meter shows the level before the curve, which is what can clip.

### Capture rate

The DA7213 runs one clock for playback and capture. When every output plays
at once, `codec_tap.py` plays mpv's output at the speaker's rate (44.1 kHz with
SBC). A capture at 48 kHz then locked the card at 48 kHz, and ALSA resampled
the tap's copy with linear interpolation (no better converter is installed).
The tap also dropped about 52 frames a second.

So `CodecZero._capture_rate()` uses the tap's rate when mpv plays to
`safydo_multi`, and 48 kHz otherwise. It writes the rate to
`/run/audio-player/codec_rate` for `codec_capture.sh` and passes it to
`raw_pcm_options()`. Measured: card at 44.1 kHz both ways, and the tap dropped
0 frames in 10 s.

### Input meters

While a live input plays, the **Live inputs** panel shows its level as the codec
records it: before mpv, the EQ and the volume, so it answers "is there sound?"
even with everything muted. Line in has two bars (L, R) and the mic one. The
solid part is RMS and the faint part is the peak, which holds and then falls at
12 dB/s. The scale runs from -60 to 0 dBFS: green, amber from -12, red from -3.
The panel also shows:

- a **Clipping** lamp, held 1.5 s, when a sample comes within 0.04 dB of full scale
- **No signal** after 2 s below -60 dBFS (nothing plugged in, or the source is silent)
- **Waiting for the input…** while nothing is measured yet

How it works: `scripts/codec_meter.py` sits in the capture path
(`codec_capture.sh` runs `codec_meter.py FIFO LEVEL -- arecord …`).

1. It opens the FIFO first, then starts arecord. In the other order arecord
   would fill the pipe before mpv reads, and that backlog would stay as
   latency in front of a live mic.
2. It passes every byte on as it arrives.
3. Once per 50 ms window it writes `{t, peak[2], rms[2], clip}` (dBFS) to
   `/run/audio-player/codec_level.json`.
4. The backend adds that to the 20 Hz WebSocket frames as `input`
   (`CodecZero.input_level`). It is stale after 1 s without a write.

There is no numpy on the board and no audioop in Python 3.13. Measuring every
sample in Python cost 13 % of a Pi 3 A+ core, so the peak is taken from every
4th frame and the RMS from every 16th, and the mono mic is measured once. That
is about 3 % while an input plays, and nothing otherwise.

**The mic is sent mono**: the left channel on both. It is one capsule on both
ADC channels, and the ALC below works per channel: with it on, the two drifted
apart (measured -27 vs -40 dB) and the voice moved to one side. The backend
writes the playing input to `/run/audio-player/codec_input` for the meter.

### Automatic level (AGC)

The DA7213's own **ALC** works in the codec, at no CPU cost. It is switched on
per input in **Settings → Hardware → Automatic level**, or with the **AGC** chip
under the meter, and is off by default. It works only on the input that plays.

| Setting | Default | Range |
|---|---|---|
| `line_in_agc`, `mic_agc` | off | on/off |
| `agc_target_db`: the top of the window | -18 dBFS | -30..-6, 1.5 dB steps |
| `agc_max_gain_db`: the most it adds, and the most it takes off | 24 dB | 6..42, 6 dB steps |

The ALC keeps the level between the target minus 9 dB and the target:

- below that window it adds gain, above it it takes gain off
- below -66 dBFS it adds nothing, so hiss and an empty input stay quiet
- it acts fast downwards (attack 704/fs) and slowly upwards (release 11264/fs,
  hold 3968/fs), so it doesn't breathe between words

`alc_commands()` in `codec_zero.py` sets the parameters first and the switch
last, because turning it on runs the driver's offset calibration. When it is
off, the switch goes off before the saved mic and aux gains are written, so
those are the gains that stay.

Measured on the 3 A+ with the mic in a quiet room: -48 dBFS peak with AGC off,
about -24 with it on (target -18).

## API

- `GET /api/codec`: presence, card, settings, ranges, `output_active`, `listening`.
- `PUT /api/codec {line_out, speaker, line_in, mic, *_db, line_in_type, line_in_agc, mic_agc, agc_target_db, agc_max_gain_db}`: 400 on a bad value. `line_in_db` is stored under the type in use (or the `line_in_type` in the same request).
- The input level arrives on the WebSocket (`/ws/status`) as `input` in every frame while an input plays.
- `POST /api/codec/play {input: line_in|mic}`, `POST /api/codec/stop`.
- `GET /api/outputs`: mode (together, wired, bluetooth, none), each output's level
  and balance, the delay and the relay's status.
- `PUT /api/outputs {together, wired_delay_ms, hdmi_delay_ms, bt_pan, bt_volume, line_out_db,
  line_out_pan, speaker_db, speaker_channel}`: 400 on a bad value.

## Measured on the 3 A+ (2026-12-03)

Line out plays a station at 48 kHz (S32 to the codec). Switching the wired output
off mid-stream moved playback back to the JBL Go 3 (SBC-XQ) and carried on. Mic
and line in switch back and forth live; a stream started over a live input ends
the capture and unroutes the input.
