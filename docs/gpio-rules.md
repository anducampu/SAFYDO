# GPIO header rules

Safety is the first rule. Every board SAFYDO supports on the 40-pin header is
described in `backend/services/gpio_boards.py` (`SPECS`), and one function,
`conflict(a, b)`, decides whether two boards may be on together. Every "on"
(Settings switches, MQTT, the API) goes through `GpioBoards.refusal()`, in the
backend, so the UI can't be talked around it.

## The rules, in order

1. **Alone.** A board marked `alone` runs with nothing else on the header. A new
   board is `alone` until its spec has been reviewed for sharing, and every HAT
   SAFYDO doesn't know (found by its ID EEPROM) is alone.
2. **Covers the header.** A board that sits over the 40 pins (any HAT, the
   Blinkt) leaves no room for anything else, whatever its pins.
3. **Pins.** Two boards never share a pin. One exception: the I2C bus (GPIO 2/3)
   may carry two I2C devices at *different* addresses.
4. **Power.** The worst-case draw on the 3.3 V pins together stays within
   `RAIL_3V3_BUDGET_MA` (250 mA). A board that can draw more caps itself in
   software (the 5x5 matrix does).
5. **Found wins.** A board that answered on the header is never overruled by one
   the owner only says is there (the Blinkt and FM TX can't be detected).

On top, the owner's choices: the Blinkt and the 5x5 matrix are offered only when
no tuner or HAT answered; switching FM TX on turns the Blinkt off first instead
of being refused.

Count every pin a board *touches* when it is fitted the usual way, not only the
ones the software uses: the 5x5 matrix breakout sits on pins 1-9, so its INT pin
takes GPIO 4 (pin 7) even though SAFYDO never reads it, and FM TX can't run
with it (found by the owner, 2026-12-21).

GPIO 17 is listened to before anything is driven: it is an *output* of the Inky
pHAT (BUSY) and the reset the Si4705's probe drives. A line that holds its level
against both of the Pi's pulls belongs to a board, and no probe that drives pins
runs then. A board that holds it without being recognised counts as an unknown HAT.

Each board that can be detected is asked at every start and on **Scan again**.
One that is switched on but no longer answers is switched off and its
config.txt block removed, so its pins are free after the next reboot.

## The boards today

| Board | Pins (BCM) | I2C | Covers header | Detected | Shares with |
|---|---|---|---|---|---|
| DABBoard FM tuner | 7-11 (SPI0), 18-21 (I2S), 23 | – | yes | SPI probe | nothing |
| Si4705 FM tuner | 2, 3, 17, 27, 18-21 | 0x11 | no | I2C probe | nothing (owner's rule) |
| Codec Zero / any HAT | its own | – | yes | HAT EEPROM | nothing |
| Blinkt (8 LEDs) | 23, 24 | – | yes | no | nothing (FM TX replaces it) |
| FM transmitter | 4 | – | no | no | nothing on the header |
| 5x5 RGB matrix | 2, 3, 4 (INT) | 0x74 | no | I2C probe | nothing yet |
| Inky pHAT e-paper | 8, 10, 11 (SPI0), 17 (BUSY), 22, 27, 2, 3 | 0x50 | yes | listens on GPIO 17, then a panel reset | nothing |
| LCD plate with buttons | 2, 3 | 0x20 | yes | reads the MCP23017 registers | nothing |

Settings → Hardware → GPIO header → *Header rules* lists the same, live from the
backend (`GET /api/hardware`: `boards`, `rules`).

## Adding a board

1. Add a `BoardSpec` to `SPECS`: every pin it touches as fitted, its I2C
   addresses, `covers_header`, its 3.3 V worst case. Leave `alone=True`.
2. If it can be detected, add a probe that **only reads** (an I2C address read,
   an ID register) and only runs when nothing else owns its pins. Call it from
   `GpioBoards.scan()`, with a "configured" check that retires it when gone.
3. Write down why it is safe to share (pins, power, what its signals do to the
   others), set `alone=False`, and add the pair to `tests/test_ledmatrix.py`'s
   rule tests.
4. Develop on the 3 A+, ship to both boards.
