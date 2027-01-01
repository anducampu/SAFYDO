"""Station logos among a website's pictures.

Run from the repo root: python3 -m unittest tests.test_page_logos
"""

from __future__ import annotations

import time
import unittest
from unittest import mock

from backend.services import page_logos as pl
from backend.services import station_lookup as sl

PAGE = """
<img class="logo x" src="/slam/slam-logo.png" alt="logo"/>
<img src="https://cdn.example/a/slam-1207.png" alt=""/>
<img src="https://api.example/1/slam-algemeen_2000x2000.jpg?format=webp" alt="SLAM! Algemeen 2000X2000"/>
<img src="https://api.example/2/slam-non-stop_2000x2000.jpg" alt="SLAM! Non Stop 2000X2000"/>
<img src="https://api.example/3/slam-hidp_2000x2000.jpg" alt="SLAM! Hidp 2000X2000"/>
<img src="https://api.example/4/slam-90s_2000x2000.jpg" alt="SLAM! 90S 2000X2000"/>
<img src="https://api.example/5/slam-tbr_2000x2000.jpg" alt="SLAM! TBR 2000X2000"/>
<img alt="Mixmarathon" src="https://cdn.example/photo/mixmarathon-1207.png"/>
<img src="data:image/gif;base64,xx" data-src='/x/slam-juize.jpg'/>
<img alt="Sponsor" srcset="/s/a.jpg?w=1 120w, /s/b,c.jpg?w=2 900w"/>
<img src="https://api.example/6/slam-dance-1000_1920x1080_v1.jpg" alt="SLAM Dance 1000"/>
"""


def first(name: str, site: str = "slam.nl", html: str = PAGE) -> tuple[str | None, str | None]:
    channel, brand = pl.rank(pl.page_images(html, f"https://www.{site}/"), [name], site)
    stem = lambda x: x[0]["url"].rsplit("/", 1)[-1].split("?")[0] if x else None  # noqa: E731
    return stem(channel), stem(brand)


class PageLogos(unittest.TestCase):
    def test_each_channel_gets_its_own(self):
        for name, want in {
            "SLAM! NON-STOP": "slam-non-stop_2000x2000.jpg", "SLAM! Nonstop (AAC)": "slam-non-stop_2000x2000.jpg",
            "SLAM! '90s": "slam-90s_2000x2000.jpg", "SLAM! HOUSUH IN DE PAUZUH": "slam-hidp_2000x2000.jpg",
            "SLAM! THE BOOM ROOM": "slam-tbr_2000x2000.jpg", "SLAM! JUIZE": "slam-juize.jpg",
        }.items():
            with self.subTest(name):
                self.assertEqual(first(name)[0], want)

    def test_the_brand_itself(self):
        self.assertEqual(first("SLAM!"), (None, "slam-logo.png"))
        brand = pl.rank(pl.page_images(PAGE, "https://www.slam.nl/"), ["SLAM!"], "slam.nl")[1]
        self.assertEqual([i["url"].rsplit("/", 1)[-1].split("?")[0] for i in brand],
                         ["slam-logo.png", "slam-algemeen_2000x2000.jpg"])

    def test_no_guessing(self):
        self.assertIsNone(first("SLAM! MIXMARATHON")[0])  # a programme's photo, without the brand
        self.assertIsNone(first("SLAM! '80s")[0])
        self.assertEqual(first("Dance", "other.com"), (None, None))

    def test_seen_on_real_sites(self):
        none = (None, None)
        for name, site, html, want in (
            ("AMSTERDAM FUNK CHANNEL", "afc.fm", '<img src="/u/afc-the-finest-2026-756x425.jpg" alt="">', none),
            ("RADIO GUERRILLA", "guerrillaradio.ro", '<img src="/userphoto/21.jpg" alt="Guerrilla">', none),
            ("ROCK FM", "rockfm.ro", '<img class="logo" src="/2026/rock-romania_1.jpg" alt="">', none),
            ("Pure fm berlin", "pure-fm.de", '<img src="/u/cover-pure-berlinreport.jpg" alt="">', none),
            ("Europe 1", "europe1.fr", '<img src="/img/home/micro.jpg" alt="Europe 1">', none),
            ("SomaFM Groove Salad", "somafm.com", '<img src="/logos/120/groovesalad120.jpg" alt="SomaFM">', ("groovesalad120.jpg", None)),
            ("DISCOTHEQUE", "andu.ro", '<img src="/u/discotheque-logo-cleaned.webp" alt="">', ("discotheque-logo-cleaned.webp", None)),
        ):
            with self.subTest(name):
                self.assertEqual(first(name, site, html), want)

    def test_accents(self):
        html = '<img src="/l/antenne-k%C3%A4rnten.png" alt="">'
        self.assertEqual(first("ANTENNE KAERNTEN", "antenne.at", html)[0], "antenne-k%C3%A4rnten.png")

    def test_logo_with_one_more_word(self):
        self.assertEqual(first("Radio Cafe Romania", "radiocafe.ro", '<img src="/a/logo-about.png" alt="Radio Cafe">')[1], "logo-about.png")

    def test_lazy_and_srcset(self):
        urls = [i["url"] for i in pl.page_images(PAGE, "https://www.slam.nl/")]
        self.assertIn("https://www.slam.nl/x/slam-juize.jpg", urls)
        self.assertIn("https://www.slam.nl/s/b,c.jpg?w=2", urls)

    def test_addresses_a_browser_reads_differently(self):
        ok = sl.PLAIN_URL_RE.fullmatch
        for url in ("https://a.nl/x y.png", "http://192.168.2.1\\@a.nl/x.png", "http://a.nl\\.b.nl/x", "http://u@a.nl/x", "http://a.nl/x\\y", "http://[::1]/x", "http://a.nl\t/x"):
            self.assertIsNone(ok(url), url)
        for url in ("https://api.a.nl:8443/m/w_320,h_320/k%C3%A4.jpg?format=webp&w=1", "http://a.nl"):
            self.assertTrue(ok(url), url)

    def test_hostile_pages_are_quick(self):
        n = 600_000
        start = time.monotonic()
        for html in ("<img " * (n // 5), "<img " + "a" * n + ">", "<img a" + " " * n + ">", "<img " + "a='" * (n // 3) + ">",
                     '<img srcset="' + ", " * 9000 + '">'):
            pl.page_images(html, "https://x.example/")
        self.assertLess(time.monotonic() - start, 3)

    def test_spaces_in_file_names(self):
        got = pl.page_images('<img src="/u/my logo.png" alt="">', "https://a.nl/")[0]
        self.assertEqual((got["url"], got["label"]), ("https://a.nl/u/my%20logo.png", "my logo"))

    def test_domain_by_name(self):
        self.assertTrue(pl.names_site("SLAM! JUIZE", "slam.nl"))
        self.assertTrue(pl.names_site("Radio Cafe Romania", "radiocafe.ro"))
        self.assertFalse(pl.names_site("Fip Tape", "radiofrance.fr"))
        self.assertFalse(pl.names_site("Radio One", "radio.com"))


class Website(unittest.TestCase):
    LIST = [{"name": "SLAM!", "homepage": "https://www.slam.nl/"}, {"name": "Other", "homepage": "https://other.com/"}]

    def test_order(self):
        w = lambda **k: sl._website(k.get("url", ""), k.get("name", "SLAM! JUIZE"), k.get("home"), k.get("entry"), k.get("icy"), self.LIST)  # noqa: E731
        self.assertEqual(w(home="https://mine.nl/", icy="https://icy.nl"), "https://mine.nl/")
        self.assertEqual(w(icy="https://icy.nl"), "https://icy.nl")
        self.assertEqual(w(), "https://www.slam.nl/")
        self.assertEqual(w(name="Radio Cafe", url="https://live.radiocafe.ro/live.aac"), "https://www.radiocafe.ro/")
        self.assertIsNone(w(name="Impact", icy="http://www.shoutcast.com"))
        self.assertIsNone(w(name="Nobody", url="http://192.0.2.7:8000/x"))

    def test_found_before_the_icons(self):
        got: list[str] = []

        def download(url, allow_svg=False):
            got.append(url)
            return b"x", "jpg", 2000

        with mock.patch.multiple(sl, _icy_info=lambda u: (None, None), _directory_entry=lambda *a: None,
                                 _fetch_page=lambda *a, **k: (PAGE, "https://www.slam.nl/"), _download_image=download,
                                 host_allowed=lambda u, public: "cdn.example" not in u):
            self.assertIn("slam-90s", sl.find_logo("http://x.example/s", "SLAM! '90s", "https://www.slam.nl/")["source"])
            options = sl.logo_options("http://x.example/s", "SLAM! '90s", "https://www.slam.nl/")
        self.assertEqual(len(got), 1)
        self.assertIn("slam-90s", options["images"][0]["url"])
        self.assertFalse(any("cdn.example" in i["url"] for i in options["images"]))  # not a public address


if __name__ == "__main__":
    unittest.main()
