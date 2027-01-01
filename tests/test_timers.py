"""Sleep timer and alarms, on a clock the tests turn by hand.

Run from the repo root: python3 -m unittest tests.test_timers
"""

from __future__ import annotations

import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock
from zoneinfo import ZoneInfo

from backend.services import timers as tm

RO = ZoneInfo("Europe/Bucharest")


def at(text: str, zone=RO) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=zone).timestamp()


def alarm(**kw) -> dict:
    return {"time": "07:00", "days": [], "source": {"type": "station", "id": "one", "name": "One"}, **kw}


class FakeMpv:
    def __init__(self, box) -> None:
        self.box = box

    def available(self):
        return True

    def get_property_safe(self, name, default=None):
        b = self.box
        return {"idle-active": b.playing is None, "pause": b.paused, "eof-reached": b.ended,
                "time-pos": None if b.playing is None else b.pos()}.get(name, default)


class FakePlayer:
    """Plays what `works` allows; position follows the clock unless stalled."""

    def __init__(self, test) -> None:
        self.t, self.mpv = test, FakeMpv(self)
        self.playing, self.paused, self.muted, self.volume, self.gain = None, False, True, 10, 0.0
        self.saved, self.stopped_at, self.stalled, self.stops = {}, 0.0, False, 0

    def pos(self):
        return 5.0 if self.stalled else self.t.now

    def stop(self):
        self.stopped_at, self.playing, self.stops = self.t.now, None, self.stops + 1

    def set_gain(self, part, db):
        self.gain = db

    def set_mute(self, on):
        self.muted = on

    volume_set_at = picked_at = 0.0

    def set_volume(self, v, by_hand=True):
        self.volume = v
        if by_hand:  # as PlayerService does
            self.volume_set_at, self.gain = self.t.now, 0.0

    def saved_state(self):
        return self.saved

    recording = ended = False

    def recording_active(self):
        return self.recording

    def snapshot(self):
        return {"saved": self.saved, "playing": self.playing, "volume": self.volume, "muted": self.muted}


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.now, self.start = 1000.0, at("2026-12-23 06:59:00")  # a Wednesday
        self.player = FakePlayer(self)
        self.works, self.played = {"one", "two", "chime"}, []
        zone = mock.patch.object(tm, "zone_name", lambda: "Europe/Bucharest")
        zone.start()
        self.addCleanup(zone.stop)
        self.t = self.service()

    def service(self):
        t = tm.Timers(self.player, Path(self.dir.name), self.play, lambda: self.played.append("shutdown"), self.restore, Path(self.dir.name) / "run.json",
                      mono=lambda: self.now, wall=lambda: self.start + self.now - 1000)
        t._stop.wait = lambda s: self.turn(s)  # waiting is time passing
        return t

    def turn(self, s):
        self.now += s
        return False

    def play(self, source):
        name = source.get("id", source["type"])
        self.played.append(name)
        if name not in self.works:
            raise RuntimeError("dead")
        self.player.playing, self.player.stalled, self.player.paused = name, False, False
        if name != "chime":
            self.player.saved = {"source": "stream", "url": name}

    def restore(self, before):
        self.player.saved, self.player.playing, self.player.paused = before["saved"], before["playing"], False

    def run_for(self, seconds, step=1.0):
        end = self.now + seconds
        while self.now < end:
            self.now += step
            self.t.tick()


class Calendar(Base):
    def test_days_and_next(self):
        a = {**tm.clean_alarm(alarm(days=[0, 4])), "id": "x"}
        self.assertEqual(tm.next_at(a, at("2026-12-23 08:00"), RO), at("2026-12-25 07:00"))
        self.assertEqual(tm.next_at(a, at("2026-12-25 07:00"), RO), at("2026-12-28 07:00"))
        self.assertIsNone(tm.next_at({**a, "enabled": False}, at("2026-12-23 08:00"), RO))
        once = {**a, "days": []}
        self.assertEqual(tm.next_at(once, at("2026-12-23 08:00"), RO), at("2026-12-24 07:00"))

    def test_same_clock_time_over_the_change_to_summer_time(self):
        a = {**tm.clean_alarm(alarm(days=list(range(7)))), "id": "x"}
        # 28 March 2027: 03:00 becomes 04:00 in Romania.
        self.assertEqual(tm.next_at(a, at("2027-03-27 08:00"), RO), at("2027-03-28 07:00"))
        self.assertEqual(at("2027-03-28 07:00") - at("2027-03-27 07:00"), 23 * 3600)
        skipped = {**a, "time": "03:30"}
        ring = tm.next_at(skipped, at("2027-03-27 08:00"), RO)
        self.assertEqual(datetime.fromtimestamp(ring, RO).strftime("%d %H:%M"), "28 04:30")

    def test_bad_input(self):
        for bad in (alarm(time="7:00"), alarm(time="24:00"), alarm(days=[7]), alarm(source=None),
                    alarm(source={"type": "station"}), alarm(source={"type": "shell", "id": "x"}),
                    alarm(source={"type": "radio", "frequency_khz": "x"}), alarm(backup={"type": "x"})):
            with self.assertRaises(ValueError):
                self.t.save(bad)
        with self.assertRaises(ValueError):
            tm.set_zone("../../etc/passwd")


class Ringing(Base):
    def test_rings_once_rises_and_ends(self):
        self.t.save(alarm(volume=50, ramp_min=2, stop_after_min=10))
        self.run_for(58)
        self.assertEqual(self.played, [])
        self.run_for(5)
        self.assertEqual(self.played, ["one"])
        self.assertEqual((self.player.volume, self.player.muted), (50, False))
        self.assertLess(self.player.gain, -30)
        self.run_for(60)
        self.assertAlmostEqual(self.player.gain, -20, delta=3)
        self.run_for(70)
        self.assertEqual(self.player.gain, 0)
        self.run_for(9 * 60)
        self.assertIsNone(self.player.playing)
        self.assertFalse(self.t.alarms()[0]["enabled"])  # it was for once
        self.run_for(120)
        self.assertEqual(self.played, ["one"])

    def test_dead_station_then_backup_then_chime(self):
        self.t.save(alarm(backup={"type": "station", "id": "two", "name": "Two"}))
        self.works = {"two", "chime"}
        self.run_for(65)
        self.assertEqual(self.player.playing, "two")
        self.player.playing = None  # that one dies too
        self.works = {"chime"}
        self.run_for(10)
        self.assertEqual(self.player.playing, "chime")
        self.run_for(120)
        self.assertEqual(self.player.playing, "chime")

    def test_a_stream_that_hangs_is_replaced(self):
        self.t.save(alarm())
        self.run_for(65)
        self.player.stalled = True
        self.run_for(40)
        self.assertEqual(self.player.playing, "chime")

    def test_a_stream_that_ends_is_replaced(self):
        """mpv then holds its last moment and says "paused": nobody paused it."""
        self.t.save(alarm())
        self.run_for(65)
        self.player.stalled = self.player.paused = self.player.ended = True
        self.t.tick()
        self.assertIsNotNone(self.t.status()["ring"])
        real = self.play

        def play(source):
            self.player.ended = False
            real(source)

        self.t.play = play
        self.run_for(15)
        self.assertEqual(self.player.playing, "chime")

    def test_speaker_off_keeps_trying(self):
        self.t.save(alarm())
        self.works = set()
        self.run_for(300)
        self.assertEqual(self.t.status()["ring"]["phase"], "waiting")
        self.works = {"one", "chime"}
        self.run_for(30)
        self.assertEqual(self.player.playing, "one")

    def test_stop_ends_it(self):
        self.t.save(alarm())
        self.run_for(65)
        self.player.stop()
        self.run_for(100)
        self.assertIsNone(self.t.status()["ring"])
        self.assertEqual((self.played, self.player.gain), (["one"], 0))

    def test_choosing_something_else_ends_it_without_stopping_that(self):
        self.t.save(alarm())
        self.run_for(65)
        self.player.saved, stops = {"source": "stream", "url": "other"}, self.player.stops
        self.run_for(3)
        self.assertIsNone(self.t.status()["ring"])
        self.assertEqual((self.player.playing, self.player.gain, self.player.stops), ("one", 0, stops))

    def pick(self, name):
        """The user taps a station on the page."""
        self.player.picked_at = self.now
        self.play({"type": "station", "id": name})

    def test_choosing_while_it_waits_for_the_speaker(self):
        self.t.save(alarm(ramp_min=5))
        self.works = set()
        self.run_for(70)
        self.assertEqual(self.t.status()["ring"]["phase"], "waiting")
        self.works = {"one", "two", "chime"}
        self.now += 1
        self.pick("two")
        self.run_for(60)
        self.assertEqual((self.t.status()["ring"], self.player.playing, self.player.gain), (None, "two", 0))

    def test_choosing_while_a_source_opens(self):
        self.t.save(alarm())
        real, stops = self.play, self.player.stops

        def slow(source):
            real(source)
            self.now += 1
            self.pick("two")

        self.t.play = slow
        self.run_for(70)
        self.assertEqual((self.t.status()["ring"], self.player.playing, self.player.stops), (None, "two", stops))

    def test_choosing_the_last_station_during_the_chime(self):
        self.play({"type": "station", "id": "two"})
        self.t.save(alarm(source={"type": "chime"}, stop_after_min=5))
        self.run_for(70)
        self.assertEqual(self.player.playing, "chime")
        self.pick("two")
        self.run_for(400)
        self.assertEqual((self.t.status()["ring"], self.player.playing), (None, "two"))

    def test_a_card_that_cannot_be_written(self):
        self.t.save(alarm())
        with mock.patch.object(self.t, "_write", side_effect=OSError("No space left on device")):
            self.run_for(65)
        self.assertEqual(self.player.playing, "one")

    def test_next_link_takes_seconds_to_open(self):
        self.t.save(alarm())
        self.run_for(65)
        with mock.patch.object(self.player, "pos", lambda: None):  # loaded, no position yet
            self.run_for(12)
        self.run_for(30)
        self.assertEqual((self.played, self.player.playing), (["one"], "one"))

    def busy(self, times):
        real, left = self.player.stop, [times]

        def stop():
            if left[0]:
                left[0] -= 1
                raise TimeoutError("mpv IPC busy")
            real()

        return mock.patch.object(self.player, "stop", stop)

    def test_stop_with_a_busy_mpv(self):
        self.play({"type": "station", "id": "two"})
        self.t.try_alarm(self.t.save(alarm(volume=50, enabled=False))["id"])
        self.run_for(5)
        with self.busy(1):
            self.t.dismiss()
        self.assertEqual(self.player.gain, 0)
        self.run_for(3)
        self.assertEqual((self.player.playing, self.player.volume), ("two", 10))

    def test_stations_that_got_another_id(self):
        self.t.save(alarm(source={"type": "station", "id": "old"}, backup={"type": "link", "id": "old"}))
        self.t.rename_stations({"old": "one"})
        got = self.service().alarms()[0]
        self.assertEqual((got["source"]["id"], got["backup"]["id"]), ("one", "old"))

    def test_volume_set_by_hand_stays(self):
        self.t.save(alarm(volume=50, ramp_min=5))
        self.run_for(90)
        self.assertLess(self.player.gain, -20)
        self.player.set_volume(12)
        self.run_for(200)
        self.assertEqual((self.player.volume, self.player.gain), (12, 0))
        self.player.playing = None  # the next source doesn't take it back either
        self.run_for(20)
        self.assertEqual((self.player.playing, self.player.volume, self.player.gain), ("chime", 12, 0))
        self.t.snooze()  # a new ring, the alarm's own volume again
        self.run_for(605)
        self.assertEqual(self.player.volume, 50)
        self.assertLess(self.player.gain, -30)

    def state(self):
        p = self.player
        return p.playing, p.saved, p.volume, p.muted, p.gain

    def test_try_puts_everything_back(self):
        self.play({"type": "station", "id": "two"})
        self.t.set_sleep(30)
        was, a = self.state(), self.t.save(alarm(volume=50, ramp_min=1, enabled=False))["id"]
        ends = {
            "stop": lambda: self.player.stop(),
            "dismiss": lambda: self.t.dismiss(),
            "pause": lambda: setattr(self.player, "paused", True),
            "volume, then stop": lambda: (self.player.set_volume(33), self.run_for(2), self.player.stop()),
            "try again, then stop": lambda: (self.t.try_alarm(a), self.run_for(5), self.player.stop()),
            "snooze, then cancel": lambda: (self.t.snooze(), self.run_for(5), self.t.dismiss()),
            "a backend restart": lambda: (setattr(self, "t", self.service()), self.run_for(2), self.player.stop()),
        }
        for how, end in ends.items():
            with self.subTest(how):
                self.t.try_alarm(a)
                self.run_for(10)
                self.assertEqual((self.player.playing, self.player.volume, self.player.muted), ("one", 50, False))
                self.assertTrue(self.t.status()["ring"]["trial"])
                self.assertIsNone(self.t.status()["sleep_left"])
                end()
                self.run_for(2)
                self.assertEqual(self.state(), was)
                self.assertIsNone(self.t.status()["ring"])
                self.assertGreater(self.t.status()["sleep_left"], 1500)

    def test_try_and_choose_something_else(self):
        self.play({"type": "station", "id": "two"})
        self.t.try_alarm(self.t.save(alarm(volume=50, enabled=False))["id"])
        self.run_for(5)
        self.player.saved, self.player.playing = {"source": "stream", "url": "three"}, "three"
        self.run_for(3)
        self.assertEqual((self.player.playing, self.player.volume, self.player.muted), ("three", 10, False))

    def test_try_refused(self):
        a = self.t.save(alarm(enabled=False))["id"]
        self.player.recording = True
        with self.assertRaises(ValueError):
            self.t.try_alarm(a)
        self.player.recording = False
        self.t.ring({**self.t.alarms()[0]})
        with self.assertRaises(ValueError):
            self.t.try_alarm(a)

    def test_a_real_alarm_puts_nothing_back(self):
        self.play({"type": "station", "id": "two"})
        self.t.save(alarm(volume=50, ramp_min=0))
        self.run_for(70)
        self.player.stop()
        self.run_for(5)
        self.assertEqual((self.player.playing, self.player.volume), (None, 50))

    def test_stop_while_it_is_still_opening(self):
        self.t.save(alarm(backup={"type": "station", "id": "two"}))
        real = self.play

        def silent(source):  # opens, never moves; Stop comes meanwhile
            real(source)
            self.player.stalled = True
            self.t._stop.wait = lambda s: (self.turn(s), self.player.stop())[0]

        self.t.play = silent
        self.run_for(90)
        self.assertEqual(self.played, ["one"])
        self.assertEqual((self.t.status()["ring"], self.player.playing), (None, None))

    def test_file_and_link_sources(self):
        for source in ({"type": "file", "id": "/media/usb/" + "a" * 300 + ".mp3"}, {"type": "link", "id": "abc"},
                       {"type": "radio", "frequency_khz": 93500}):
            self.assertEqual(self.t.save(alarm(source=source))["source"]["type"], source["type"])
        for source in ({"type": "file", "id": "/media/usb/\udce9.mp3"}, {"type": "radio", "frequency_khz": 60000}):
            with self.assertRaises(ValueError):
                self.t.save(alarm(source=source))

    def test_snooze(self):
        self.t.save(alarm(snooze_min=5))
        self.run_for(65)
        self.assertTrue(self.t.snooze())
        self.run_for(280)
        self.assertIsNone(self.player.playing)
        self.assertEqual(self.t.status()["ring"]["phase"], "snoozed")
        self.run_for(30)
        self.assertEqual(self.player.playing, "one")
        self.assertTrue(self.t.dismiss())
        self.assertFalse(self.t.dismiss())
        self.assertIsNone(self.player.playing)

    def test_restart_of_the_backend(self):
        self.t.save(alarm())
        self.run_for(65)
        self.t = self.service()
        self.run_for(30)
        self.assertEqual((self.played, self.t.status()["ring"]["phase"]), (["one"], "ringing"))
        self.t.snooze()
        self.t = self.service()
        self.run_for(620)
        self.assertEqual(self.played, ["one", "one"])

    def test_missed_by_minutes_rings_missed_by_hours_does_not(self):
        self.t.save(alarm(days=list(range(7))))
        self.now += 10 * 60  # power back nine minutes late
        self.t.tick()
        self.assertEqual(self.played, ["one"])
        self.t.dismiss()
        self.now += 23 * 3600 + 3 * 3600
        self.run_for(5)
        self.assertEqual(self.played, ["one"])

    def test_set_after_its_time_means_tomorrow(self):
        self.now += 5 * 60
        self.t.save(alarm())
        self.run_for(60)
        self.assertEqual(self.played, [])

    def test_storage(self):
        saved = self.t.save(alarm(name="Work\x00\n", days=[4, 0, 0], volume=500))
        got = self.service().alarms()[0]
        self.assertEqual((got["name"], got["days"], got["volume"]), ("Work", [0, 4], 100))
        with self.assertRaises(KeyError):
            self.t.save(alarm(), "nope")
        self.assertTrue(self.t.delete(saved["id"]))
        (Path(self.dir.name) / "alarms.json").write_text("{broken")
        self.assertEqual(self.service().alarms(), [])


class Sleep(Base):
    def test_fades_and_stops(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(15)
        self.run_for(13 * 60)
        self.assertEqual(self.player.gain, 0)
        self.run_for(90)
        self.assertAlmostEqual(self.player.gain, -20, delta=2)
        self.run_for(40)
        self.assertEqual((self.player.playing, self.player.gain, self.t.status()["sleep_left"]), (None, 0, None))

    def test_stop_at_once(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(1, "stop")
        self.run_for(55)
        self.assertEqual((self.player.playing, self.player.gain), ("one", 0))
        self.run_for(10)
        self.assertIsNone(self.player.playing)

    def test_shutdown(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(1, "shutdown")
        self.t.set_sleep(2)  # more time keeps the action
        self.assertEqual(self.t.status()["sleep_action"], "shutdown")
        self.run_for(100)
        self.assertLess(self.player.gain, -20)
        self.player.stop()  # the box still goes off
        self.run_for(30)
        self.assertEqual(self.played, ["one", "shutdown"])
        with self.assertRaises(ValueError):
            self.t.set_sleep(5, "reboot")

    def test_shutdown_with_an_mpv_that_never_answers(self):
        self.t.set_sleep(1, "shutdown")
        with mock.patch.object(self.player, "stop", side_effect=TimeoutError("busy")):
            self.run_for(70)
        self.assertEqual(self.played, ["shutdown"])

    def test_shutdown_not_allowed(self):
        self.t.set_sleep(60, "shutdown")
        for minutes, action in ((1, None), (1, "shutdown")):
            with self.assertRaises(ValueError):
                self.t.set_sleep(minutes, action, allow_shutdown=False)
        self.assertGreater(self.t.status()["sleep_left"], 3500)
        self.t.set_sleep(0, allow_shutdown=False)  # cancelling is fine
        self.assertIsNone(self.t.status()["sleep_left"])
        self.t.set_sleep(5, allow_shutdown=False)
        self.assertEqual(self.t.status()["sleep_action"], "fade")

    def test_volume_set_during_the_fade(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(1)
        self.run_for(30)
        self.player.set_volume(30)
        self.run_for(1)
        self.assertGreater(self.player.gain, -4)
        self.run_for(15)
        self.assertAlmostEqual(self.player.gain, -21, delta=3)
        self.run_for(20)
        self.assertIsNone(self.player.playing)

    def test_off_and_more_time_during_the_fade(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(1)
        self.run_for(30)
        self.assertLess(self.player.gain, -10)
        self.t.set_sleep(11)
        self.assertEqual(self.player.gain, 0)
        self.t.set_sleep(0)
        self.run_for(1000)
        self.assertEqual(self.player.playing, "one")

    def test_stop_clears_it(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(1)
        self.run_for(30)
        self.player.stop()
        self.run_for(2)
        self.assertEqual((self.player.gain, self.t.status()["sleep_left"]), (0, None))

    def test_survives_a_backend_restart(self):
        self.play({"type": "station", "id": "one"})
        self.t.set_sleep(5)
        self.t = self.service()
        self.run_for(310)
        self.assertIsNone(self.player.playing)

    def test_an_alarm_beats_it(self):
        self.t.save(alarm())
        self.t.set_sleep(2)
        self.run_for(200)
        self.assertEqual(self.player.playing, "one")

    def test_chime_file(self):
        import wave

        path = tm.make_chime(Path(self.dir.name) / "c.wav")
        with wave.open(str(path)) as w:
            self.assertEqual((w.getnchannels(), w.getnframes() // w.getframerate()), (1, 3))


if __name__ == "__main__":
    unittest.main()
