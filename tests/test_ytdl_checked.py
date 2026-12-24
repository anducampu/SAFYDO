import importlib.util
import io
import json
import subprocess
import sys
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

_spec = importlib.util.spec_from_file_location(
    "ytdl_checked", Path(__file__).resolve().parent.parent / "scripts" / "ytdl_checked.py")
yc = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(yc)


def answer(n, **extra):
    return json.dumps({"url": f"https://rr1.googlevideo.com/v?n={n}", "protocol": "https",
                       "http_headers": {"User-Agent": "x"}, **extra}).encode()


class Checked(unittest.TestCase):
    def play(self, results, dead):
        out = mock.Mock(buffer=io.BytesIO())
        results = [subprocess.CompletedProcess([], rc, body) for rc, body in results]
        with mock.patch.object(yc.subprocess, "run", side_effect=results) as run, \
                mock.patch.object(yc, "refused", side_effect=lambda u, h: u[-1] in dead), \
                mock.patch.object(sys, "stdout", out), mock.patch.object(sys, "stderr", io.StringIO()):
            code = yc.run(["-J", "--", "https://www.youtube.com/watch?v=x"])
        return code, out.buffer.getvalue(), run.call_count

    def test_good_address_is_asked_for_once(self):
        self.assertEqual(self.play([(0, answer(1))], ""), (0, answer(1), 1))

    def test_dead_address_is_asked_for_again(self):
        self.assertEqual(self.play([(0, answer(1)), (0, answer(2))], "1"), (0, answer(2), 2))

    def test_gives_up_after_the_last_try(self):
        code, body, calls = self.play([(0, answer(i)) for i in range(1, 6)], "12345")
        self.assertEqual((code, body, calls), (0, answer(yc.TRIES), yc.TRIES))

    def test_error_is_passed_on(self):
        self.assertEqual(self.play([(1, b"")], ""), (1, b"", 1))

    def test_error_while_asking_again_keeps_the_first_answer(self):
        self.assertEqual(self.play([(0, answer(1)), (1, b"")], "1"), (0, answer(1), 2))

    def test_what_is_checked(self):
        self.assertEqual(len(yc.addresses(answer(1).decode())), 1)
        both = json.dumps({"requested_formats": [json.loads(answer(1)), json.loads(answer(2))]})
        self.assertEqual(len(yc.addresses(both)), 2)
        self.assertEqual(yc.addresses(answer(1, protocol="m3u8_native").decode()), [])
        self.assertEqual(yc.addresses(json.dumps({"_type": "playlist", "entries": []})), [])
        self.assertEqual(yc.addresses(json.dumps({"url": "https://evil.example/googlevideo.com", "protocol": "https"})), [])
        for bad in ("", "null", "[]", "not json"):
            self.assertEqual(yc.addresses(bad), [])

    def test_only_a_403_counts_as_refused(self):
        def err(code):
            return urllib.error.HTTPError("u", code, "", {}, None)
        for effect, want in ((err(403), True), (err(404), False), (err(503), False), (TimeoutError(), False)):
            with mock.patch.object(yc.urllib.request, "urlopen", side_effect=effect):
                self.assertIs(yc.refused("https://rr1.googlevideo.com/v", {}), want)

    def test_asks_for_the_whole_file(self):
        # A dead address still answers a small piece with 206.
        with mock.patch.object(yc.urllib.request, "urlopen") as urlopen:
            self.assertFalse(yc.refused("https://rr1.googlevideo.com/v", {"User-Agent": "x"}))
        self.assertEqual(urlopen.call_args.args[0].get_header("Range"), "bytes=0-")

    def test_other_sites_go_straight_to_ytdlp(self):
        for url, direct in (("https://soundcloud.com/a/b", True), ("https://notyoutube.com/", True),
                            ("https://music.youtube.com/watch?v=x", False), ("https://youtu.be/x", False)):
            with mock.patch.object(sys, "argv", ["y", "-J", "--", url]), \
                    mock.patch.object(yc.os, "execv", side_effect=SystemExit) as ex, \
                    mock.patch.object(yc, "run", return_value=0) as run:
                try:
                    yc.main()
                except SystemExit:
                    pass
                self.assertEqual((ex.called, run.called), (direct, not direct), url)


if __name__ == "__main__":
    unittest.main()
