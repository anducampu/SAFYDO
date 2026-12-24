"""Station logos among the pictures of a website (station_lookup downloads them).

A broadcaster with many channels shows each one's logo on its page, while the
site's icons only carry the brand. A picture is matched by what it calls itself
(alt text, title, file name) against the station's name: all its own words, run
together or not ("NON-STOP", nonstop), or their initials ("The Boom Room", tbr).
"""

from __future__ import annotations

import re
import unicodedata
import urllib.parse
from html import unescape

# Bounded: the page is anybody's, and an open-ended pattern takes minutes on a
# page made for it (srcsets do run to thousands of characters).
IMG_RE = re.compile(r"<img\b[^<>]{0,20000}>", re.I)
ATTR_RE = re.compile(r"""(?<![\w:-])([\w:-]{1,40})\s{0,8}=\s{0,8}(?:"([^"]*)"|'([^']*)')""")
NAME_TAGS_RE = re.compile(r"\[[^]]*]|\([^)]*\)")
MAX_IMAGES = 300
# Say nothing about which channel it is.
GENERIC = {"radio", "fm", "am", "dab", "live", "stream", "online", "web", "webradio", "station", "hq", "hd",
           "aac", "mp", "mp3", "ogg", "opus", "flac", "kbps", "the", "www", "com", "net"}
# In a picture's name: the brand itself rather than one of its channels.
BRAND = {"logo", "algemeen", "general", "generic", "main", "default", "brand", "allgemein"}
FILLER = {"icon", "cover", "tile", "square", "vierkant", "image", "img", "thumb", "small", "large", "big", "new",
          "rgb", "white", "black", "wit", "zwart", "color", "colour", "transparent", "copy", "final", "px", "v", "x", "w", "h"}


def words(text: str) -> list[str]:
    """Lower case, no accents, apostrophes joined; ae/oe/ue read as their umlauts."""
    t = unicodedata.normalize("NFKD", unescape(text).lower())
    t = "".join(c for c in t if not unicodedata.combining(c)).replace("ß", "ss")
    t = re.sub(r"['’‘`]", "", t)
    return [re.sub(r"([aou])e", r"\1", w) for w in re.findall(r"[a-z0-9]+", t)]


def _attrs(tag: str) -> dict[str, str]:
    return {m[1].lower(): unescape(m[2] if m[2] is not None else m[3]) for m in ATTR_RE.finditer(tag)}


def _largest(srcset: str) -> str:
    best, size = "", -1.0
    for part in re.split(r",\s+", srcset.strip()):
        bits = part.split()
        if not bits:
            continue
        m = re.fullmatch(r"([\d.]+)[wx]", bits[1]) if len(bits) > 1 else None
        n = float(m[1]) if m and m[1].count(".") < 2 and m[1] != "." else 0.0
        if n > size:
            best, size = bits[0], n
    return best


def page_images(html: str, page_url: str) -> list[dict]:
    """[{"url", "label", "words", "logo"}] of the page's <img>s, each once.
    "logo": the page itself calls it one."""
    out: dict[str, dict] = {}
    for m in IMG_RE.finditer(html):
        a = _attrs(m.group(0))
        src = next((v for v in (a.get("data-src"), a.get("data-lazy-src"), a.get("src"),
                                _largest(a.get("srcset") or a.get("data-srcset") or ""))
                    if v and not v.startswith("data:")), "")
        try:
            url = urllib.parse.urljoin(page_url, src.strip().replace(" ", "%20")) if src else ""
            stem = urllib.parse.unquote(urllib.parse.urlsplit(url).path.rsplit("/", 1)[-1])
        except ValueError:
            continue
        if not url.lower().startswith(("http://", "https://")) or url in out:
            continue
        stem = re.sub(r"\.\w{2,5}$", "", stem)
        label = (a.get("alt") or a.get("title") or a.get("aria-label") or "").strip()
        said = words(f"{label} {stem}")
        out[url] = {"url": url, "label": label or stem, "words": said,
                    "logo": "logo" in said or "logo" in f"{a.get('class', '')} {a.get('id', '')}".lower()}
        if len(out) >= MAX_IMAGES:
            break
    return list(out.values())


def _run_of(said: list[str], run: str) -> set[str]:
    """The neighbouring words that spell `run` together ("groove", "salad" or
    "groovesalad120"); a word that merely begins with it doesn't count."""
    for i in range(len(said)):
        text = ""
        for j in range(i, len(said)):
            text += said[j]
            if text.startswith(run) and re.fullmatch(r"\d*", text[len(run):]):
                return set(said[i:j + 1])
            if not run.startswith(text):
                break
    return set()


def _split(name: str, site: str) -> tuple[set[str], list[str], str]:
    """(the site's own words in the name, the channel's words, their initials)."""
    all_words = words(NAME_TAGS_RE.sub(" ", name)) or words(name)
    label = "".join(words(site.split(".", 1)[0]))
    brand = {w for w in all_words if len(w) >= 3 and w not in GENERIC and w in label}
    brand |= {w for w in all_words if brand and w.isdigit() and w in label}  # Europe 1
    rest = [w for w in all_words if w not in brand]
    initials = "".join(w[0] for w in rest)
    own = [w for w in rest if w not in GENERIC and not (w.isdigit() and int(w) in (32, 48, 64, 96, 128, 160, 192, 256, 320))]
    return brand | ({label} if label else set()), own, initials if len(rest) >= 3 else ""


def rank(images: list[dict], names: list[str], site: str) -> tuple[list[dict], list[dict]]:
    """(pictures of this very channel, pictures of the brand), best first.
    [site]: the website's domain, slam.nl."""
    channel: list[tuple[int, int, dict]] = []
    brands: list[tuple[int, int, dict]] = []
    for i, img in enumerate(images):
        said = set(img["words"])
        joined = "".join(img["words"])
        # File names that are only a number or a checksum say nothing.
        noise = {w for w in said if re.fullmatch(r"\d+(x\d+)*|(?=.*\d)[0-9a-f]{12,}", w)}
        best = None
        ours = False
        odd = 0  # words that belong to something else
        for name in names:
            brand, own, initials = _split(name, site)
            branded = any(b in said or (len(b) >= 5 and b in joined) for b in brand)
            ours = ours or branded
            extra = {w for w in said - brand - set(own) - BRAND - FILLER - GENERIC if w not in noise}
            if own:
                run = _run_of(img["words"], "".join(own))
                whole = set(own) <= said or bool(run)
                extra -= run
                short = bool(initials) and initials in said
                # One word alone is not enough: "charts.jpg" can be anything.
                if (whole and (branded or img["logo"] or len(own) > 1)) or (short and branded):
                    extra.discard(initials)
                    left = len(extra) + (0 if whole else 1)
                    if left <= 1:  # more words: a show, an event, a person
                        best = left if best is None else min(best, left)
            odd = max(odd, len(extra))
        if best is not None:
            channel.append((best, i, img))
        elif ours and (img["logo"] or said & BRAND) and odd <= (1 if "logo" in said else 0):
            brands.append((odd, i, img))
    return [t[2] for t in sorted(channel, key=lambda t: t[:2])], [t[2] for t in sorted(brands, key=lambda t: t[:2])]


def names_site(name: str, site: str) -> bool:
    """Whether the domain is the station's by name: slam.nl for "SLAM! Juize",
    radiocafe.ro for "Radio Cafe Romania"."""
    label = "".join(words(site.split(".", 1)[0]))
    said = words(NAME_TAGS_RE.sub(" ", name))
    if len(label) < 3 or label in GENERIC:
        return False
    return label in said or (len(label) >= 5 and any("".join(said[i:]).startswith(label) for i in range(len(said))))
