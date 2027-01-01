#!/usr/bin/env python3
"""Now playing on an HDMI screen (docs/hdmi.md).

Draws with Pillow straight into the firmware's framebuffer: no display driver,
no desktop. Everything is placed relative to the picture's height, so any
resolution looks the same. Live data comes from the backend's WebSocket; the
card (name, logo or cover) is asked for only when the music changes, and only
the parts that changed are drawn.

    hdmi_screen.py                         on the screen
    hdmi_screen.py --png FILE WxH CARD.json STATUS.json     one picture, for a test
"""

from __future__ import annotations

import asyncio
import colorsys
import contextlib
import fcntl
import json
import os
import signal
import struct
import sys
import time
import urllib.request
import warnings

from PIL import Image, ImageChops, ImageDraw, ImageFont

BASE = "http://127.0.0.1:8000"
LOGOS = "/var/lib/audio-player/logos"
COVERS = "/run/audio-player/covers"
FONT = "/usr/share/fonts/truetype/dejavu/DejaVuSans{}.ttf"
BG, WHITE, SOFT, DIM, TILE, TRACK = (5, 5, 8), (255, 255, 255), (215, 215, 230), (150, 150, 170), (18, 18, 25), (27, 27, 37)
ACCENT = (255, 90, 180)
GENRES = {  # the web page's colours for the common ones; any other gets its own hue
    "HOUSE": "ff6b35", "DEEP": "3a86ff", "DANCE": "f72585", "DISCO": "ff70a6", "CHILL": "4ecdc4", "JAZZ": "c9a227",
    "ROCK": "e63946", "CLASSIC": "a8dadc", "AC": "9b5de5", "CHR": "00bbf9", "TOP40": "fee440", "HITS": "ffd166",
    "TALK": "90be6d", "PSY": "b5179e", "DNB": "a855f7", "REGGAE": "2a9d8f", "LOUNGE": "e9c46a", "TRANCE": "5e60ce",
    "TECHNO": "8338ec", "EASY LISTENING": "cdb4db",
}
METER_FPS = 15
FORMATS = ("PNG", "JPEG", "GIF", "WEBP", "ICO")
MAX_PIXELS = 2048 * 2048  # 16 MB as RGBA: well inside the unit's MemoryMax
FBIOGET_VSCREENINFO, FBIOGET_FSCREENINFO = 0x4600, 0x4602


def rgb(text: str) -> tuple[int, int, int]:
    return int(text[0:2], 16), int(text[2:4], 16), int(text[4:6], 16)


def accent(color: str, genre: str) -> tuple[int, int, int]:
    """The station's own colour, else its genre's."""
    color = str(color or "").lstrip("#")
    if len(color) == 6 and all(c in "0123456789abcdefABCDEF" for c in color):
        return rgb(color)
    first = str(genre or "").split(",")[0].strip().upper()
    if not first:
        return ACCENT
    if first in GENRES:
        return rgb(GENRES[first])
    h = 0
    for ch in first:
        h = (h * 31 + ord(ch)) & 0xFFFFFFFF
    return tuple(round(c * 255) for c in colorsys.hls_to_rgb((h % 360) / 360, 0.64, 0.7))


class Screen:
    """The framebuffer, 16 or 32 bits a pixel."""

    def __init__(self, path: str = "/dev/fb0") -> None:
        self.fd = os.open(path, os.O_RDWR)
        var = struct.unpack("40I", fcntl.ioctl(self.fd, FBIOGET_VSCREENINFO, bytes(160)))
        fix = fcntl.ioctl(self.fd, FBIOGET_FSCREENINFO, bytes(80))
        self.w, self.h, self.bpp = var[0], var[1], var[6]
        self.red_low = var[8] == 0  # red in the low bits
        # line_length sits behind smem_start (a long), smem_len, 4 words and 3 shorts.
        size = struct.calcsize("l")
        self.line = struct.unpack_from("I", fix, 16 + size + 4 * 4 + 4 * 2)[0]
        if self.line < self.w * self.bpp // 8:
            self.line = self.w * self.bpp // 8
        if self.bpp not in (16, 32):
            raise SystemExit(f"{self.bpp} bits a pixel is not supported")

    def show(self, im: Image.Image, x: int = 0, y: int = 0) -> None:
        data, row = pixels(im, self.bpp, self.red_low), im.width * self.bpp // 8
        at = y * self.line + x * self.bpp // 8
        if x == 0 and row == self.line:
            os.pwrite(self.fd, data, at)
            return
        for i in range(im.height):
            os.pwrite(self.fd, data[i * row:(i + 1) * row], at + i * self.line)


HIGH_R = [c & 0xF8 for c in range(256)]
HIGH_G = [c >> 5 for c in range(256)]
LOW_G = [(c & 0x1C) << 3 for c in range(256)]
LOW_B = [c >> 3 for c in range(256)]


def pixels(im: Image.Image, bpp: int, red_low: bool = False) -> bytes:
    r, g, b = im.split()
    if red_low:
        r, b = b, r
    if bpp == 32:
        return Image.merge("RGBX", (b, g, r, b)).tobytes()
    low = ImageChops.add(g.point(LOW_G), b.point(LOW_B))
    high = ImageChops.add(r.point(HIGH_R), g.point(HIGH_G))
    return Image.merge("LA", (low, high)).tobytes()


def open_picture(path: str) -> Image.Image:
    """A logo or cover, or an error for one too big. Pillow checks every picture
    it opens before decoding it, also the one inside an ICO."""
    Image.MAX_IMAGE_PIXELS = MAX_PIXELS
    with warnings.catch_warnings():
        warnings.simplefilter("error", Image.DecompressionBombWarning)
        with Image.open(path, formats=FORMATS) as im:
            return im.convert("RGBA")


class Painter:
    """The layout. `put(image, x, y)` gets every part that changed."""

    def __init__(self, w: int, h: int, put) -> None:
        self.w, self.h, self.put = w, h, put
        self.u = min(h / 1080, w / 1440)  # 4:3 screens: the width decides
        self.m = round(max(w, h) * 0.04)  # clear of a TV's cut-off edges
        self.fonts: dict = {}
        self.color = ACCENT
        self.top: tuple | None = None
        self.bottom: tuple | None = None
        self.bars: list[int] = [-1, -1]
        self.peak = [0.0, 0.0]
        self.wave = Image.new("RGB", (1, 1))

    def s(self, n: float) -> int:
        return max(1, round(n * self.u))

    def font(self, size: float, bold: bool = False):
        px = max(14, self.s(size))
        if (px, bold) not in self.fonts:
            self.fonts[px, bold] = ImageFont.truetype(FONT.format("-Bold" if bold else ""), px)
        return self.fonts[px, bold]

    def fit(self, text: str, width: int, sizes, lines: int, bold: bool = False) -> tuple:
        """(font, rows): the biggest size that fits, else cut with an ellipsis."""
        for size in sizes:
            font, rows = self.font(size, bold), [""]
            for word in str(text).split():
                more = f"{rows[-1]} {word}".strip()
                if font.getlength(more) <= width:
                    rows[-1] = more
                else:
                    rows.append(word)
            if len(rows) <= lines and all(font.getlength(r) <= width for r in rows):
                return font, rows
        rows = rows if rows[0] else rows[1:]
        cut = len(rows) > lines
        rows = rows[:lines]
        for i, row in enumerate(rows):
            if font.getlength(row) > width or (cut and i == lines - 1):
                while row and font.getlength(row + "…") > width:
                    row = row[:-1]
                rows[i] = row.rstrip() + "…"
        return font, rows

    # --- the card ----------------------------------------------------------------

    def art(self, card: dict, size: int) -> Image.Image | None:
        for folder, name in ((COVERS, card.get("cover")), (LOGOS, card.get("logo"))):
            name = os.path.basename(str(name or ""))
            if not name or name.endswith(".svg"):
                continue
            try:
                im = open_picture(os.path.join(folder, name))
            except Exception:  # noqa: BLE001 - a damaged picture: the name alone
                continue
            im.thumbnail((size, size), Image.Resampling.LANCZOS)
            if im.width < size and im.height < size:
                f = min(size / im.width, size / im.height)
                im = im.resize((max(1, round(im.width * f)), max(1, round(im.height * f))), Image.Resampling.LANCZOS)
            alpha = im.getchannel("A")
            tile = TILE
            if alpha.getextrema()[0] < 250:
                # See-through: a dark logo gets a light tile, a light one a dark tile.
                hist = im.convert("L").histogram(alpha.point(lambda a: 255 if a > 127 else 0))
                if sum(i * n for i, n in enumerate(hist)) < 110 * max(1, sum(hist)):
                    tile = (240, 240, 244)
                pad = round(size * 0.08)
                inner = im.resize((max(1, im.width - 2 * pad), max(1, im.height - 2 * pad)), Image.Resampling.LANCZOS)
            else:
                inner = im
            out = Image.new("RGB", (size, size), tile)
            out.paste(inner, ((size - inner.width) // 2, (size - inner.height) // 2), inner)
            mask = Image.new("L", (size, size), 0)
            ImageDraw.Draw(mask).rounded_rectangle((0, 0, size - 1, size - 1), radius=size // 16, fill=255)
            framed = Image.new("RGB", (size, size), BG)
            framed.paste(out, (0, 0), mask)
            return framed
        return None

    def card(self, card: dict, title: str, color: str, genre: str = "") -> None:
        """Everything but the clock and the meter."""
        self.top = self.bottom = None
        self.bars = [-1, -1]
        im = Image.new("RGB", (self.w, self.h), BG)
        d = ImageDraw.Draw(im)
        if card.get("idle"):
            self.color = ACCENT
            self.put(im, 0, 0)
            return
        chips = [str(c) for c in card.get("chips") or [] if c]
        self.color = accent(color, genre)
        size = min(self.s(440), round(self.w * 0.34))
        top = round(self.h * 0.5 - size * 0.56)
        x = self.m + self.s(56)
        art = self.art(card, size)
        if art is not None:
            im.paste(art, (x, top))
            x += size + self.s(70)
        width = self.w - self.m - x
        head = str(card.get("head") or "")
        sub = str(card.get("sub") or "")
        if not sub and title and title.casefold() != head.casefold():
            sub = title
        y = top
        d.text((x, y), str(card.get("kind") or "NOW PLAYING"), font=self.font(30, True), fill=self.color)
        y += max(24, self.s(58))
        font, rows = self.fit(head, width, (88, 72, 58), 2, True)
        for row in rows:
            d.text((x, y), row, font=font, fill=WHITE)
            y += round(font.size * 1.2)
        y += self.s(20)
        font, rows = self.fit(sub, width, (54, 46, 38), 2)
        for row in rows:
            d.text((x, y), row, font=font, fill=SOFT)
            y += round(font.size * 1.25)
        d.text((x, max(top + size, y + self.s(40))), "   ".join(chips), font=self.font(30), fill=DIM, anchor="ls")
        self.put(im, 0, 0)

    # --- the parts that move --------------------------------------------------------

    def strip(self, clock: str, host: str) -> None:
        if self.top == (clock, host):
            return
        self.top = (clock, host)
        im = Image.new("RGB", (self.w - 2 * self.m, max(24, self.s(70))), BG)
        d = ImageDraw.Draw(im)
        d.text((0, 0), "SAFYDO", font=self.font(44, True), fill=self.color)
        d.text((im.width, 0), clock, font=self.font(44), fill=SOFT, anchor="ra")
        self.put(im, self.m, self.m)

    def foot(self, left: str, right: str, part: float | None) -> None:
        """Speaker and volume, over the level meter; a file's progress."""
        key = (left, right, None if part is None else round(part * self.w))
        if self.bottom == key:
            return
        self.bottom = key
        im = Image.new("RGB", (self.w - 2 * self.m, max(26, self.s(64))), BG)
        d = ImageDraw.Draw(im)
        font = self.font(30)
        d.text((im.width, 0), right, font=font, fill=DIM, anchor="ra")
        room = im.width - round(font.getlength(right)) - self.s(40)
        d.text((0, 0), self.fit(left, max(1, room), (30,), 1)[1][0] if left else "", font=font, fill=DIM)
        if part is not None:
            y = im.height - max(3, self.s(6))
            d.rectangle((0, y, im.width, im.height), fill=TRACK)
            d.rectangle((0, y, round(im.width * max(0.0, min(1.0, part))), im.height), fill=self.color)
        self.put(im, self.m, self.h - self.m - self.s(70) - im.height)

    def meter(self, levels, dt: float) -> None:
        """Two bars, left over right, with a peak mark that falls slowly."""
        width, bar, gap = self.w - 2 * self.m, max(6, self.s(20)), max(3, self.s(10))
        for i in range(2):
            level = max(0.0, min(1.0, float(levels[i]) if i < len(levels) else 0.0))
            self.peak[i] = max(level, self.peak[i] - dt * 0.35)
            key = round(level * width) * 10000 + round(self.peak[i] * width)
            if key == self.bars[i]:
                continue
            self.bars[i] = key
            im = Image.new("RGB", (width, bar), TRACK)
            d = ImageDraw.Draw(im)
            if level > 0:
                d.rectangle((0, 0, round(level * width), bar), fill=self.color)
            if self.peak[i] > 0.01:
                at = round(self.peak[i] * (width - 3))
                d.rectangle((at, 0, at + max(2, self.s(4)), bar), fill=WHITE)
            self.put(im, self.m, self.h - self.m - 2 * bar - gap + i * (bar + gap))

    def idle(self, clock: str, foot: str) -> None:
        """A big clock that moves a little every minute, so nothing burns in."""
        if self.top == (clock, foot):
            return
        self.top = (clock, foot)
        minute = int(time.time() // 60)
        im = Image.new("RGB", (self.w, self.h), BG)
        d = ImageDraw.Draw(im)
        x = self.w // 2 + (minute % 7 - 3) * self.s(30)
        y = self.h // 2 + (minute % 5 - 2) * self.s(30)
        d.text((x, y), clock, font=self.font(260, True), fill=SOFT, anchor="mm")
        d.text((x, y + self.s(200)), foot, font=self.font(38), fill=DIM, anchor="mm")
        self.put(im, 0, 0)


# --- live ---------------------------------------------------------------------------


def key_of(status: dict) -> tuple:
    """Changes when the card does."""
    player = status.get("player") or {}
    mpv, radio = player.get("mpv") or {}, status.get("radio") or {}
    if mpv.get("idle", True) and not radio.get("listening"):
        return ("idle",)
    meta = (player.get("saved") or {}).get("meta") or {}
    return (mpv.get("path"), mpv.get("title"), meta.get("logo"), meta.get("color"), radio.get("listening"),
            radio.get("frequency_khz"), radio.get("name"), radio.get("radio_text"))


def lines_of(status: dict) -> tuple[str, str, float | None]:
    """(speaker, volume, progress) for the bottom."""
    player, bt = status.get("player") or {}, status.get("bluetooth") or {}
    mpv = player.get("mpv") or {}
    left = f"{bt.get('device')}  {bt.get('codec') or ''}".strip() if bt.get("connected") and bt.get("device") else ""
    right = "Muted" if player.get("muted") else f"Volume {player.get('volume_config', 0)} %"
    if mpv.get("paused"):
        right = f"Paused   {right}"
    part = None
    # A live input isn't "live" to the player (no rewind), and has no end either.
    live = player.get("live") or (player.get("saved") or {}).get("source") == "codec"
    if not live and mpv.get("duration") and not (status.get("radio") or {}).get("listening"):
        part = float(mpv.get("position") or 0) / float(mpv["duration"])
    return left, right, part


def draw(p: Painter, card: dict, status: dict) -> None:
    clock = time.strftime("%H:%M")
    if card.get("idle"):
        p.idle(clock, str(card.get("foot") or ""))
        return
    p.strip(clock, str(card.get("foot") or ""))
    p.foot(*lines_of(status))


def title_of(status: dict) -> str:
    """The song. A station that sends none has a piece of its address there."""
    if (status.get("radio") or {}).get("listening"):
        return str((status.get("radio") or {}).get("radio_text") or "")
    mpv = ((status.get("player") or {}).get("mpv")) or {}
    title, path = str(mpv.get("title") or ""), str(mpv.get("path") or "")
    return "" if title and path.split("?")[0].endswith(title.split("?")[0]) else title


def look_of(status: dict) -> tuple[str, str]:
    """(the station's own colour, its genre)"""
    meta = ((status.get("player") or {}).get("saved") or {}).get("meta") or {}
    return str(meta.get("color") or ""), str(meta.get("genre") or "")


def fetch(path: str) -> dict:
    with urllib.request.urlopen(BASE + path, timeout=20) as r:
        return json.load(r)


async def follow(p: Painter) -> None:
    import websockets  # noqa: PLC0415

    key: tuple | None = None
    card: dict = {"idle": True}
    drawn = 0.0
    async with websockets.connect(BASE.replace("http", "ws", 1) + "/ws/status", max_size=None) as ws:
        async for message in ws:
            body = json.loads(message)
            now = time.monotonic()
            if "player" in body:
                new = key_of(body)
                if new != key:
                    try:
                        card = await asyncio.to_thread(fetch, "/api/hdmi/card")
                    except Exception as exc:  # noqa: BLE001 - next second again
                        print(f"card: {exc}", flush=True)
                        continue
                    key = new
                    p.card(card, title_of(body), *look_of(body))
                draw(p, card, body)
            if key and not card.get("idle") and now - drawn >= 1 / METER_FPS - 0.01:
                p.meter((body.get("spectrum") or body).get("bands") or [], min(1.0, now - drawn))
                drawn = now


async def run() -> None:
    screen = Screen()
    p = Painter(screen.w, screen.h, screen.show)
    task = asyncio.current_task()
    asyncio.get_running_loop().add_signal_handler(signal.SIGTERM, task.cancel)
    try:
        while True:
            try:
                await follow(p)
            except (OSError, ValueError) as exc:
                print(f"backend: {exc}", flush=True)
            except Exception as exc:  # noqa: BLE001 - websockets' own closed/refused
                if not type(exc).__module__.startswith("websockets"):
                    raise
            await asyncio.sleep(2)  # the backend is starting again; the picture stays
    finally:
        screen.show(Image.new("RGB", (screen.w, screen.h)))  # black: sound may go on


def main(argv: list[str]) -> int:
    if argv[:1] == ["--png"] and len(argv) == 5:
        w, h = (int(n) for n in argv[2].split("x"))
        im = Image.new("RGB", (w, h))
        p = Painter(w, h, lambda part, x, y: im.paste(part, (x, y)))
        card, status = (json.load(open(f)) for f in argv[3:5])
        p.card(card, title_of(status), *look_of(status))
        draw(p, card, status)
        if not card.get("idle"):
            p.meter((0.72, 0.61), 0.0)
        im.save(argv[1])
        return 0
    with contextlib.suppress(asyncio.CancelledError, KeyboardInterrupt):
        asyncio.run(run())
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
