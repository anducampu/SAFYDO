# 16x2 LCD plate with buttons

The generic "I2C interface 16x2 LCD Pi Plate with KeyPad and RGB LED" (a copy of
[Adafruit's 1110](https://www.adafruit.com/product/1110)), as a display and five
buttons for SAFYDO. Code: `backend/services/lcdplate.py` (detection, chip, keys,
text), `lcd_media.py` (what it says, where Left and Right lead). Rules:
[gpio-rules.md](gpio-rules.md).

## The board

One MCP23017 port expander at I2C **0x20** (GPIO 2/3, no other pin) does everything:

| Expander | | |
|---|---|---|
| GPA0-4 | Select, Right, Down, Up, Left | pressed = low, pull-ups in the chip |
| GPA5 | display backlight | low = on; Chinese plate only |
| GPA6, GPA7, GPB0 | LED red, blue, green | low = on; Adafruit: red, green, blue |
| GPB1-4 | display D7, D6, D5, D4 | HD44780, four bits |
| GPB5, GPB6, GPB7 | display E, R/W, RS | |

- **Backlight:** can be switched by software, on or off. The expander has no PWM,
  so it can't be dimmed; the same goes for the LED (seven colours, one brightness).
- **Green and blue** are swapped on the Chinese plate this was made with. If yours shows
  blue while playing, it is wired like Adafruit's: please open an issue on GitHub.
- **The small screw (trimmer)** is the display's **contrast** on Adafruit's plate, and
  so most likely on the copies. An empty or all-blocks display usually needs only that.
- On **Adafruit's** plate the three colours are the backlight itself and there is no
  separate LED: set *Plate* to "RGB backlight".
- The plate's interrupt pin goes nowhere, so the buttons are read 25 times a second.

Pin map: [Adafruit_Python_CharLCD](https://github.com/adafruit/Adafruit_Python_CharLCD)
(MIT) and, for the copies' backlight pin, [ZPUI](https://github.com/ZeroPhone/ZPUI).
Checked on a real Chinese plate on a Pi 3 A+; Adafruit's own was never tried.

## Fitting it

Power off, plate on the first 26 pins (pin 1 to pin 1), power on. Settings → Hardware
→ **LCD plate with buttons** appears when it answered; switch it on there. I2C comes
on at once and at every boot (`SAFYDO LCDPLATE` block in config.txt).

It is found by reading 22 bytes at 0x20, the expander's whole register file. Nothing
is written before you switch it on, because another board at 0x20 could be relays.
Anything else built on an untouched MCP23017 looks the same: only switch it on if it
is this plate.

## The keys

| Key | |
|---|---|
| Up / Down | volume ±5, repeating while held |
| Left / Right | previous / next of whatever plays |
| Select | play / pause |
| Select twice | pages: address and IP, codec, clock and volume, sleep timer |
| Hold Select | sleep timer 30, 60, 90 min, off |

The three Select actions can be changed in Settings. Left and Right follow the source:

- station: the next one in the list (all, or favorites only)
- folder, file playlist, link playlist: the next entry, in the order it plays
- a single file or recording: the next file in its folder
- a single web link: the next one in Web links

Pressing several times shows where it leads and plays only the one you stop at.

## The display and the LED

First line: the station, or the title of a file. Second line: the song, or the
artist. Long lines scroll. A volume change from anywhere shows a bar for two seconds.
Stopped: clock and the box's address. Accents are dropped (the display has no ș or
ä); letters of another alphabet become "?".

LED: *Status* (green playing, yellow paused or muted, blue connecting, red recording),
*Sound level* (green, yellow, red with the music) or off. The backlight goes out 30 s
after the last key by default. On shutdown the display goes dark, since the header
keeps its 5 V.

By hand: `cd /opt/rpi-audio-player && sudo python3 -m backend.services.lcdplate`
says whether it answers and changes nothing.

The plate runs alone on the header, so never together with an FM tuner; its keys
have no FM functions.
