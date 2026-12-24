"""RDS PS assembly (group 0A): no names mixed from two different texts."""

import unittest

from backend.services.rds import RdsDecoder

PI = 0x5201


def ps_groups(text: str, order=(0, 1, 2, 3)):
    text = text.ljust(8)[:8]
    for seg in order:
        d = (ord(text[seg * 2]) << 8) | ord(text[seg * 2 + 1])
        yield PI, seg, 0xE0E0, d  # 0A, b's low bits = segment


class PsAssembly(unittest.TestCase):
    def feed(self, dec, text, order=(0, 1, 2, 3)):
        for a, seg, c, d in ps_groups(text, order):
            dec.feed(a, seg, c, d)

    def test_first_name_shows_after_one_set(self):
        dec = RdsDecoder()
        self.feed(dec, "RADIO 1")
        self.assertEqual(dec.ps, "RADIO 1")

    def test_no_mixed_name_while_the_text_changes(self):
        dec = RdsDecoder()
        self.feed(dec, "RADIO 1")
        self.feed(dec, "RADIO 1")
        # A scrolling PS: the new text arrives segment by segment.
        seen = set()
        for a, seg, c, d in ps_groups("NEWS NOW"):
            dec.feed(a, seg, c, d)
            seen.add(dec.ps)
        self.assertEqual(seen, {"RADIO 1"})  # one set is not yet confirmed
        self.feed(dec, "NEWS NOW")
        self.assertEqual(dec.ps, "NEWS NOW")

    def test_a_set_mixed_from_two_texts_is_not_shown(self):
        dec = RdsDecoder()
        self.feed(dec, "RADIO 1")
        self.feed(dec, "RADIO 1")
        # Segments 0-1 of one text, 2-3 of another: a garbled set.
        self.feed(dec, "AAAAAAAA", order=(0, 1))
        self.feed(dec, "BBBBBBBB", order=(2, 3))
        self.assertEqual(dec.ps, "RADIO 1")


if __name__ == "__main__":
    unittest.main()
