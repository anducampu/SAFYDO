# FM transmitter (GPIO 4)

SAFYDO can send what it plays as a stereo FM signal with RDS from GPIO 4
(header pin 7). It uses [txengine](https://github.com/miegl/txengine)
(GPL-3.0), which turns one of the SoC's clock outputs into the carrier.

> **Transmitting on FM without a licence is illegal in most countries, at any
> power.** The pin's output is a 3.3 V square wave full of odd harmonics, which
> fall into aviation and other protected bands. Use it only through a low-pass
> filter into a dummy load, or into a receiver by cable through an attenuator.
> What the box transmits is your responsibility. In Romania the rules are
> ANCOM's.

## Switching it on

Settings → Hardware → **FM transmitter**. It is offered only when nothing is
fitted on the header: one GPIO feature at a time. The DABBoard tuner and a HAT
block it, and switching it on turns the Blinkt LED meter off first. The first
time, a notice must be accepted, and its date is kept in `fmtx.notice_accepted_at`.

While it is on, an **FM TX** tab appears in Settings with these settings:

| Setting | Default | Live |
|---|---|---|
| Frequency | 87.60 MHz | restarts (≈0.5 s) |
| Power (drive strength 0-7 = 2-16 mA) | **0 (2 mA)** | restarts |
| Crystal correction | auto (against NTP time) | restarts |
| Deviation, pre-emphasis, stereo, pilot | ±75 kHz, 50 µs, auto, 6.75 kHz | restarts |
| Low-pass, limiter | 15 kHz, on | restarts |
| Input volume (0-100 %, the FM level; the main volume never reaches it) | 100 % | live |
| Gain (a trim on top) | 0 dB | live |
| RDS: on/off, station name (PS), PI, programme type, level | on, SAFYDO, 5AF0, none, 2 kHz | live |
| RadioText | what is playing ("Station: Title") | live |
| Start after a reboot | off | n/a |

The on/off switch is a marker in `/run`, so a reboot always stops the
transmitter unless **Start after a reboot** is set. Power is never left to
txengine's own default, which is the maximum (16 mA).

## How the sound gets there

mpv keeps one audio output, as it does everywhere in SAFYDO:

- **With a Bluetooth speaker connected**, mpv plays to the ALSA device
  `safydo_fmtx:DEV=<mac>` (`config/alsa/50-safydo-fmtx.conf`). That device
  is the speaker's own A2DP output, plus ALSA's `file` plugin, which pipes a
  copy of every sample to `scripts/fmtx_tap.py`, which feeds the transmitter's
  FIFO (`/run/audio-player/fmtx.fifo`). It never blocks, so the speaker never
  waits for the radio. Bluetooth sets the pace, and txengine
  corrects the drift between the two clocks. When the speaker's sample rate
  changes (a codec switch), the backend restarts the transmitter at the new rate.
- **Without one** (Bluetooth switched off, or no speaker connected), mpv plays
  to `safydo_fmtx_alone`. That is the same tap, put in front of the `snd-aloop`
  loopback card, which keeps real time. mpv is fixed at 48 kHz S16 there, so a
  track's own rate never restarts the transmitter. A speaker that connects
  later moves mpv onto the first path. (mpv's `--ao=pcm` straight into the FIFO
  paced itself too, but it is "untimed": mpv wrote it from its core thread, and
  each IPC reply waited about 1.5 s behind a blocked write.)

`/run/audio-player/fmtx.path` says which path is in use (`tap` / `alone`).
`audio-player-fmtx.service` runs `scripts/fmtx_run.sh`, which takes its flags
from `python3 -m backend.services.fmtx args`. That is the same validator the API
uses, and the unit has no `[Install]` section, so only the backend starts it.
The 1 Hz meter line goes to `/run/audio-player/fmtx.status`, and everything else
txengine prints goes to the journal.

## The relay, and three bugs that all sounded "distorted at any gain"

txengine **pulls**. The relay holds 1 s before its first write, then writes
whenever the FIFO has room, so txengine's own input buffer stays topped up. The
relay's buffer covers Bluetooth stalls (0.5-0.9 s, when mpv's writes stop and
are followed by a catch-up burst). It drops data only past 3 s, which happens
only if txengine stops reading.

What went wrong first (2026-12-02), each measured on the 3 A+:

1. **Dropped bursts.** v1 passed data on as it came and dropped what didn't fit
   the 64 KB FIFO: 19,781 txengine underruns in 295 s.
2. **Real-time pacing.** v2 sent at the input rate by the clock. That left
   txengine only the slack it happened to start with, often less than one of
   its 60 ms blocks, so it ran short on most of them (2 million silent samples
   a minute).
3. **Float read as integers.** On the speaker path, mpv plays **float** (the
   bluealsa device converts). ALSA's `file` plugin writes float as WAV "PCM,
   32 bit", the same header as S32, so the relay took the top 16 bits of each
   float: noise-like garbage at a steady -5 dBFS, whatever was playing. A
   `plug` in front of the tap now fixes its input to S32_LE. float -> S32 is
   exact, and bluealsa still converts to the codec's format, so the speaker
   loses nothing. (The no-speaker path forces mpv to S16 at 48 kHz.)

Diagnostics: create `/run/audio-player/fmtx.debug`. The next relay that starts
(`ao-reload` in mpv, or a new track that reopens the device) writes the first
10 s of what it sends txengine to `/run/audio-player/fmtx_sent.raw` (raw S16LE).
A 1 kHz tone measured THD+N -63 dB with no discontinuities on both paths.

## Volume: the main volume never reaches the transmitter (2026-12-19)

The transmitter's copy is taken after mpv, so mpv's volume used to be the FM
level too: with a wired output (or a speaker without its own volume) the main
slider changed what went on air. Now, **while the transmitter is on, mpv is
pinned at 100 % on every route** (`MpvClient.volume_pinned` =
`main_volume.split()`, and `mpv_daemon.sh` starts it at 100 when
`/run/audio-player/fmtx_on` exists), and the main volume goes onto each other
output's own level (`backend/services/main_volume.py`,
`Outputs.apply_main()`):

| Output | Where the main volume goes |
|---|---|
| USB sound card | its own mixer: Sound Processing level + main, down to the card's own bottom, then muted. A card without a mixer gets a softvol stage (`safydo_usbvol`, control `SAFYDO USB` on the Loopback card, -90..0 dB). |
| Codec Zero | the DA7213's line out and speaker gains + main; under a gain's floor that output is switched off. |
| Bluetooth speaker | its own volume while it follows the slider (as before); otherwise bluealsa's software volume, together with the balance. |

The main slider uses mpv's curve (cubic: 50 % = -18 dB), so it feels as before.
The Sound Processing levels stay as offsets on top. `apply_main()` runs from the
1 s outputs check and acts only on a change (transmitter on/off, slider, cards,
speaker); the slider also calls it at once. When the transmitter goes off, mpv
gets the main volume back (`PlayerService.desired_mpv_volume()`). Mute all still
mutes everything, FM included.

**The FM level** is FM TX -> **Input volume** (`fmtx.volume`, 0-100 %, live)
plus **Gain** (a trim, -24..+12 dB). txengine is told their sum
(`effective_gain()`, clamped to its -60..+30 dB; 0 % = -60 dB). Same curve as
the main slider.

## Meters (FM TX tab, 4 Hz)

- **Input:** peak level per channel (dBFS) of what the relay sends txengine, from
  `/run/audio-player/fmtx.level` (10 Hz). Below that: the relay's buffer and any
  samples at full scale, refills or drops.
- **Output:** peak deviation against ±75 kHz, the limiter's gain reduction (the
  larger of the HF and peak limiters), MPX power and crystal correction, from
  txengine's status line (`--status-interval 0.25`). "Input gaps" counts
  txengine's input underruns since the tab was opened; it should stay at 0.

## Wiring and filter (conducted testing)

| Header | Goes to |
|---|---|
| Pin 7 (GPIO 4, RF) | 1 nF series capacitor, then the filter input |
| Pin 9 (ground) | filter ground and coax shield |

```
pin 7 ──┤1 nF├──┬──100 nH──┬──100 nH──┬── to attenuator
                │          │          │
              15 pF      47 pF      15 pF
                │          │          │
pin 9 ──────────┴──────────┴──────────┴── coax shield
```

This is a 5-pole Butterworth low-pass at about 125 MHz, 50 Ω. On paper it gives
about 0.9 dB of loss at 108 MHz and about 41 dB at the third harmonic, which
puts that harmonic about 50 dB under the carrier. Real parts do worse: use
C0G/NP0 capacitors, short leads and a ground plane, not a breadboard. Then
put an attenuator of at least 40 dB, then a shielded cable to the receiver or SDR.
An RTL-SDR shows harmonics only roughly. Proving the spurious emissions are
within limits takes a spectrum analyser.

## Coexistence (measured on the Pi 3 A+, 2026-12-02)

- txengine modulates **PLLA**, which only clocks the GPU's 3D block. That block
  is idle on SAFYDO (os_slim removes the KMS overlay). The Bluetooth UART,
  SD card and USB are untouched, and Bluetooth stayed up throughout.
- CPU use is about 18 % of one core on the 3 A+, and the sample rate is
  190 kS/s. While transmitting, txengine holds the CPU governor at `performance`
  and restores it afterwards.
- It restores every register it touched when it stops, even after `kill -9`,
  and GPIO 4 is left an input.

## Installing txengine

The board can't build it (Rust, 512 MB), so it is cross-built on a PC:

```sh
scripts/build_txengine.sh          # armv7 musl static binary, pinned commit; needs rustup
PI_HOST=<ip> scripts/deploy.sh --build   # ships it as bin/txengine; install.sh puts it in /usr/local/bin
```

The binary is never in git. `FMTX=0` makes install.sh skip the transmitter.
Without the binary, the switch says it is not installed.
