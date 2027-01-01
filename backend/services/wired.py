"""Which wired sound cards play, and through which ALSA device (docs/usb-audio.md).

Three kinds: the Codec Zero (codec_zero.line_out / codec_zero.speaker), a USB
sound card (usb_audio.enabled) and an HDMI screen (hdmi.sound). The rules live here once, for the backend and for
the shell (mpv_daemon.sh and bt_power.sh run `python3 -m backend.services.wired
sinks`), so the two never pick different outputs. Standard library only, because
the shell runs it on its own before mpv starts.

mpv keeps one audio output in every case:

  Bluetooth speaker + wired cards -> safydo_multi: the speaker, and a copy that
                                     scripts/codec_tap.py plays to every card
  one wired card                  -> that card, straight (its own rate and format)
  several wired cards, or one     -> safydo_wired: the snd-aloop loopback card
  and the FM transmitter             keeps the time and codec_tap.py plays the
                                     copy to every card, all in step

codec_tap.py reads the cards from SINKS_FILE and follows changes while it runs.
"""

from __future__ import annotations

import copy
import functools
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Callable

ASOUND = Path("/proc/asound")
RUN = Path("/run/audio-player")
SINKS_FILE = RUN / "tap_sinks"
FMTX_MARK = RUN / "fmtx_on"
# hdmi.py: "0" no screen, "1" a screen without sound, "audio" one that takes it.
HDMI_SCREEN = RUN / "hdmi_screen"
HDMI_RETRY_S = 60.0
_hdmi_tried = 0.0
TXENGINE = Path("/usr/local/bin/txengine")
# The FM transmitter as one more card for codec_tap.py: its own tap in front of
# the loopback card (config/alsa/50-safydo-fmtx.conf).
FMTX_SINK = "plug:safydo_fmtx_alone"
WIRED_DEVICE = "alsa/safydo_wired"
# Sample formats a USB card may be set to; the rest (DSD, 8 bit) is left alone.
FORMAT_BITS = {"S16_LE": 16, "S24_3LE": 24, "S24_LE": 24, "S32_LE": 32}
# USB mixers: the slider's floor, whatever the card can do; controls that are not outputs.
MIN_DB = -60.0
NOT_OUTPUTS = re.compile(r"mic|side ?tone|line in|capture|input|monitor", re.I)
_MIXERS: dict[tuple[int, str], bool] = {}
RATES = (8000, 11025, 16000, 22050, 32000, 44100, 48000, 88200, 96000, 176400, 192000, 352800, 384000, 705600, 768000)


def flag(value: Any) -> bool:
    return str(value).strip().lower() in ("true", "1", "yes", "on")


def _read(path: Path) -> str:
    try:
        return path.read_text(errors="replace").strip()
    except OSError:
        return ""


# The cards are asked for several times a second. What is in them changes only
# with the list of cards, which is one small file. Read again now and then all
# the same: a card can be listed a moment before all of it is there.
CARDS_TTL_S = 5.0
_cards_memo: dict[str, tuple[tuple, float, Any]] = {}


def _per_card_list(look: Callable) -> Callable:
    @functools.wraps(look)
    def cached():
        listed = _read(ASOUND / "cards")
        if not listed:
            return look()
        key, now = (str(ASOUND), listed), time.monotonic()
        hit = _cards_memo.get(look.__name__)
        if hit is None or hit[0] != key or now - hit[1] > CARDS_TTL_S:
            hit = _cards_memo[look.__name__] = (key, now, look())
        return copy.deepcopy(hit[2])

    return cached


@_per_card_list
def codec_card() -> str | None:
    """The Codec Zero's ALSA card id (IQaudIOCODEC on both the IQaudIO and the
    Raspberry Pi board, but found by its codec, not by name)."""
    for info in sorted(ASOUND.glob("card*/pcm0p/info")):
        if "da7213" in _read(info):
            return _read(info.parent.parent / "id") or None
    return None


@_per_card_list
def hdmi_card() -> str | None:
    """ALSA card id of the HDMI output (snd_bcm2835), once its driver is loaded."""
    for info in sorted(ASOUND.glob("card*/pcm0p/info")):
        if "bcm2835 HDMI" in _read(info):
            return _read(info.parent.parent / "id") or None
    return None


def hdmi_takes_sound() -> bool:
    """A screen that plays sound is connected. Before the backend has looked at
    it (mpv starts first), a connected screen is enough: the user chose it."""
    word = _read(HDMI_SCREEN)
    if word:
        return word == "audio"
    from backend.services.hdmi import plugged  # noqa: PLC0415

    return plugged()


def hdmi_sink(cfg_get: Callable) -> str | None:
    """The HDMI output's ALSA card id while it plays. The driver stays out of
    memory until it is wanted (os_slim.sh blacklists it)."""
    global _hdmi_tried
    if not flag(cfg_get("hdmi.sound")) or not hdmi_takes_sound():
        return None
    card = hdmi_card()
    if card is None and (not _hdmi_tried or time.monotonic() - _hdmi_tried > HDMI_RETRY_S):
        _hdmi_tried = time.monotonic()
        try:
            subprocess.run(["/usr/sbin/modprobe", "snd_bcm2835", "enable_hdmi=1", "enable_headphones=0"],
                           capture_output=True, timeout=10, check=False)
        except (OSError, subprocess.SubprocessError):
            return None
        for _ in range(10):
            if card := hdmi_card():
                break
            time.sleep(0.1)
    return card


@_per_card_list
def usb_cards() -> list[dict]:
    """USB sound cards that can play: ALSA id, playback device, USB id, name.
    Only snd-usb-audio writes a usbid file, and a microphone has no pcm*p."""
    out = []
    for path in sorted(ASOUND.glob("card*/usbid")):
        card = path.parent
        usbid, ident = _read(path).lower(), _read(card / "id")
        devs = sorted(int(m.group(1)) for p in card.glob("pcm*p") if (m := re.fullmatch(r"pcm(\d+)p", p.name)))
        if not devs or not re.fullmatch(r"[0-9a-f]{4}:[0-9a-f]{4}", usbid) or not re.fullmatch(r"[\w-]+", ident):
            continue
        stream = _read(card / "stream0")
        name = stream.splitlines()[0].split(" at usb-")[0].strip() if stream else ident
        out.append({"id": ident, "index": card.name[4:], "dev": devs[0], "usbid": usbid, "name": name, "stream": stream})
    return out


def usb_formats(stream: str) -> list[dict]:
    """The stereo formats a card plays, from its stream file: ALSA format, bits
    and rates, lowest first."""
    found: dict[str, set[int]] = {}
    for block in stream.split("Capture:")[0].split("Altset ")[1:]:
        fmt = re.search(r"Format: (\S+)", block)
        channels = re.search(r"Channels: (\d+)", block)
        rates = re.search(r"Rates: (.+)", block)
        if not fmt or fmt.group(1) not in FORMAT_BITS or not rates or not channels or channels.group(1) != "2":
            continue
        numbers = [int(n) for n in re.findall(r"\d+", rates.group(1))]
        if "continuous" in rates.group(1) and len(numbers) >= 2:
            numbers = [r for r in RATES if numbers[0] <= r <= numbers[1]]
        found.setdefault(fmt.group(1), set()).update(numbers)
    return sorted(
        ({"format": f, "bits": FORMAT_BITS[f], "rates": sorted(r)} for f, r in found.items()), key=lambda x: x["bits"]
    )


def _int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0


def usb_choice(card: dict, rate: Any, bits: Any) -> tuple[int, str]:
    """(rate, ALSA format) to set the card to; 0 and "" = automatic. A choice the
    card does not have (another card was picked since) counts as automatic. A
    rate without a bit depth takes the deepest format that has that rate."""
    rate, bits = _int(rate), _int(bits)
    formats = usb_formats(card["stream"])
    if bits and not any(f["bits"] == bits for f in formats):
        bits = 0
    usable = [f for f in formats if (not bits or f["bits"] == bits)]
    if rate:
        with_rate = [f for f in usable if rate in f["rates"]]
        if with_rate:
            return rate, with_rate[-1]["format"]
    return 0, usable[-1]["format"] if bits else ""


def pick_usb(cards: list[dict], device: Any) -> dict | None:
    """The chosen card, or the first one while none is chosen. A chosen card that
    is unplugged is not replaced by another: that one may be headphones."""
    device = str(device or "").strip().lower()
    return next((c for c in cards if not device or c["usbid"] == device), None)


def parse_mixer(text: str) -> dict | None:
    """The playback volume in `amixer contents`: its simple name, channels and dB
    range. None when the card has none, or one without a dB scale."""
    best = None
    for block in re.split(r"(?m)^(?=numid=)", text):
        name = re.search(r"iface=MIXER,name='(.+) Playback Volume'", block)
        if not name or NOT_OUTPUTS.search(name.group(1)):
            continue
        head = re.search(r"type=INTEGER,access=\S*w\S*,values=(\d+),min=(-?\d+),max=(-?\d+)", block)
        if not head:
            continue
        values, lo, hi = (int(g) for g in head.groups())
        span = re.search(r"dBminmax(?:mute)?-min=(-?[\d.]+)dB,max=(-?[\d.]+)dB", block)
        scale = re.search(r"dBscale-min=(-?[\d.]+)dB,step=([\d.]+)dB", block)
        if span:
            db_lo, db_hi = float(span.group(1)), float(span.group(2))
        elif scale:
            db_lo = float(scale.group(1))
            db_hi = db_lo + float(scale.group(2)) * (hi - lo)
        else:
            continue
        if db_hi <= db_lo:
            continue
        index = re.search(r"name='.+',index=(\d+)", block)
        found = {
            "control": name.group(1),
            "index": int(index.group(1)) if index else 0,
            "stereo": values == 2,
            "min": max(MIN_DB, round(db_lo, 1)),
            "floor": round(db_lo, 1),  # the card's own bottom (the main volume may use it)
            "max": round(db_hi, 1),
        }
        if best is None or (found["stereo"] and not best["stereo"]):
            best = found
    return best


def usb_has_mixer(card: dict) -> bool:
    """The card has a playback volume with a dB scale. Asked once per card (the
    route is checked every second); a card amixer cannot read counts as having
    one, so it keeps the plain route it had before."""
    key = (card["index"], card["usbid"])
    if key not in _MIXERS:
        try:
            proc = subprocess.run(
                ["amixer", "-c", card["id"], "contents"],
                capture_output=True, text=True, errors="replace", timeout=10, check=False,
            )
            _MIXERS[key] = proc.returncode != 0 or parse_mixer(proc.stdout) is not None
        except (OSError, subprocess.SubprocessError):
            return True
    return _MIXERS[key]


def usb_card(cfg_get: Callable) -> dict | None:
    """The USB card to play to: switched on and plugged in."""
    if not flag(cfg_get("usb_audio.enabled")):
        return None
    return pick_usb(usb_cards(), cfg_get("usb_audio.device"))


def sinks(cfg_get: Callable) -> list[str]:
    """ALSA names of the wired cards that play now."""
    out = []
    usb = usb_card(cfg_get)
    if usb:
        # The bit depth goes for every route; the rate only where the card plays
        # alone (wired_device): a copy made for several outputs has one rate.
        fmt = usb_choice(usb, 0, cfg_get("usb_audio.bits"))[1]
        where = f"CARD={usb['id']},DEV={usb['dev']}"
        if FMTX_MARK.exists() and not usb_has_mixer(usb):
            # The transmitter on: mpv stays at 100 % and the main volume needs a
            # place on this card. No mixer of its own: a softvol stage
            # (main_volume.py). The FM sink must stay last (write_sinks).
            out.append(f"safydo_usbvol:{where},FORMAT={fmt or 'unchanged'}")
        else:
            out.append(f"safydo_usbfmt:{where},FORMAT={fmt}" if fmt else f"plughw:{where}")
    if flag(cfg_get("codec_zero.line_out")) or flag(cfg_get("codec_zero.speaker")):
        codec = codec_card()
        if codec:
            out.append(f"plughw:CARD={codec},DEV=0")
    hdmi = hdmi_sink(cfg_get)
    if hdmi:
        out.append(f"plughw:CARD={hdmi},DEV=0")
    return out


def active(cfg_get: Callable) -> bool:
    return bool(sinks(cfg_get))


def fmtx_on() -> bool:
    return FMTX_MARK.exists() and TXENGINE.is_file()


def loopback_ready() -> bool:
    if (ASOUND / "Loopback").exists():
        return True
    try:
        subprocess.run(["/usr/sbin/modprobe", "snd-aloop"], capture_output=True, timeout=10, check=False)
    except (OSError, subprocess.SubprocessError):
        return False
    return (ASOUND / "Loopback").exists()


def wired_device(names: list[str], cfg_get: Callable) -> str:
    """mpv's device for the wired cards without a Bluetooth speaker."""
    if (len(names) > 1 or fmtx_on()) and loopback_ready():
        return WIRED_DEVICE
    usb = usb_card(cfg_get)
    if usb:
        rate, fmt = usb_choice(usb, cfg_get("usb_audio.rate"), cfg_get("usb_audio.bits"))
        if rate:
            return f"alsa/safydo_usb:CARD={usb['id']},DEV={usb['dev']},RATE={rate},FORMAT={fmt}"
    hdmi = hdmi_sink(cfg_get)
    if hdmi and names[0] == f"plughw:CARD={hdmi},DEV=0":
        # 48 kHz: the one rate every screen with sound has to take.
        return f"alsa/safydo_usb:CARD={hdmi},DEV=0,RATE=48000,FORMAT=S16_LE"
    return f"alsa/{names[0]}"


def is_wired(device: str) -> bool:
    """mpv's device is wired cards only."""
    return device == WIRED_DEVICE or device.startswith(("alsa/plughw:CARD=", "alsa/safydo_usb"))


def forced_rate(device: str) -> int:
    """The rate mpv itself converts to for this device (0: none). Its resampler
    does that, not ALSA's, which only interpolates linearly."""
    m = re.search(r",RATE=(\d+)", device)
    return int(m.group(1)) if m else 0


def write_sinks(names: list[str]) -> None:
    """For codec_tap.py; the transmitter too while it is on."""
    lines = names + ([FMTX_SINK] if names and fmtx_on() else [])
    text = "".join(f"{n}\n" for n in lines)
    try:
        if SINKS_FILE.read_text() == text:
            return
    except OSError:
        pass
    RUN.mkdir(parents=True, exist_ok=True)
    tmp = SINKS_FILE.with_suffix(".tmp")
    tmp.write_text(text)
    tmp.replace(SINKS_FILE)


def _cli(argv: list[str]) -> int:
    """sinks: print the wired cards, exit 1 without any.
    prepare: the same, writes SINKS_FILE, and prints mpv's wired device."""
    if argv not in (["sinks"], ["prepare"]):
        print("usage: python3 -m backend.services.wired sinks|prepare", file=sys.stderr)
        return 2
    # The yaml helper directly, not backend.config, which imports the player stack.
    import importlib.util  # noqa: PLC0415

    root = Path(__file__).resolve().parents[2]
    spec = importlib.util.spec_from_file_location("yaml_edit", root / "scripts" / "_yaml_edit.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    tree = mod.load(root / "config" / "player.yaml")

    def cfg_get(key: str) -> Any:
        return mod.get_key(tree, key)

    names = sinks(cfg_get)
    if not names:
        return 1
    if argv == ["sinks"]:
        print("\n".join(names))
    else:
        write_sinks(names)
        print(wired_device(names, cfg_get))
    return 0


if __name__ == "__main__":
    sys.exit(_cli(sys.argv[1:]))
