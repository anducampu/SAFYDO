# 5x5 RGB matrix VU meter

The Pimoroni **5x5 RGB Matrix Breakout** (IS31FL3731 LED driver, 25 RGB LEDs) as
a VU meter, driven by `backend/services/ledmatrix.py`. It sits on header pins
1-9; its INT pin takes GPIO 4, so it never runs with the FM transmitter. Rules:
[gpio-rules.md](gpio-rules.md).

## Wiring (power off first)

The breakout's 5 pins line up with header pins 1, 3, 5, 7, 9 (outer row, from
the corner), so it can sit straight on them.

| Breakout | Pi pin | |
|---|---|---|
| 2-6V | **1 (3.3 V)** | never 5 V: the breakout's I2C pull-ups go to its supply, and 5 V on GPIO 2/3 damages the Pi |
| SDA | 3 (GPIO 2) | |
| SCL | 5 (GPIO 3) | |
| INT | 7 (GPIO 4) | left an input by SAFYDO; this is the FM transmitter's pin, so FM TX is refused while the matrix is fitted |
| GND | 9 | |

Keep the default address **0x74**. The alternative 0x77 (cut trace) is shared
with common sensors (BMP280/BME280), so SAFYDO never writes there.

## Using it

1. Fit it with the power off, power on. At start the header is scanned: with no
   tuner and no HAT, SAFYDO reads one byte at 0x74 (nothing is written; GPIO 2/3
   are driven by hand, open drain, when the I2C driver is off).
2. Settings → Hardware → **5x5 RGB matrix**: switch on. I2C is switched on at
   once (`dtparam i2c_arm=on`, no reboot) and a `SAFYDO LEDMATRIX` block in
   config.txt keeps it on at boot.
3. Pick a layout and the brightness (both live).

Switching off blanks the chip, puts it in its shutdown state, removes the block
and the live I2C overlay (unless something else in config.txt uses I2C). If the
matrix stops answering it is released at once; at the next start or Scan again
the option is switched off.

## Layouts

- **Stereo bars**: left in columns 1-2, right in 4-5, green to red from the
  bottom, a peak dot that holds 0.8 s then falls.
- **Level history**: the louder channel over the last ~0.6 s, one column per
  0.12 s, newest on the right.
- **Centre pulse**: rings from the centre (centre, 3x3, outer); the left half
  follows the left channel, the right half the right.

The levels are the same delayed L/R levels as the on-screen meter and the Blinkt
(aligned with what the speaker plays). Silence is dark.

## Power

Each lit channel is driven at the chip's constant current, scanned over 9 rows.
Every frame's draw is estimated and the whole frame is scaled down when it would
pass **120 mA** (`CURRENT_CAP_MA`), so no layout or brightness can overload the
3.3 V pins. This is an estimate from the chip's design, not a measurement.

## Cost

One ~150-byte I2C write per changed frame at up to 30 Hz (unchanged frames are
skipped), on the backend's `matrix-vu` thread. The analyzer tap runs while the
matrix is on, as for the Blinkt.

Map and chip setup from [pimoroni/rgbmatrix5x5-python](https://github.com/pimoroni/rgbmatrix5x5-python) (MIT).
