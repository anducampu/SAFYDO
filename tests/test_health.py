"""Warnings: when they begin and end, what uses the most, and MQTT.

Run from the repo root: python3 -m unittest tests.test_health
"""

from __future__ import annotations

import json
import unittest
from unittest import mock

from backend.services import health, mqtt_bridge, usage

FINE = {"cpu": 10.0, "temperature": 45.0, "ram": 45.0, "disk": 20.0}


class Warn(unittest.TestCase):
    def setUp(self) -> None:
        self.t = 1000.0
        self.cfg: dict = {}
        self.h = health.Health(self.cfg.get, self.cfg.__setitem__, now=lambda: self.t)

    def run_for(self, seconds: float, **values) -> list[str]:
        for _ in range(int(seconds / health.EVERY_S)):
            self.t += health.EVERY_S
            self.h.tick({**FINE, **values})
        return [f"{a['id']}:{a['level']}" for a in self.h.alerts()]

    def test_quiet_board(self) -> None:
        self.assertEqual(self.run_for(300), [])

    def test_a_peak_is_no_alarm(self) -> None:
        self.run_for(300)
        self.assertEqual(self.run_for(20, cpu=100.0), [])
        self.assertEqual(self.run_for(60), [])

    def test_starting_up_is_no_alarm(self) -> None:
        self.assertEqual(self.run_for(100, cpu=100.0), [])

    def test_levels_and_the_way_back(self) -> None:
        self.run_for(200)
        self.assertEqual(self.run_for(90, cpu=80.0), ["cpu:warning"])
        since = self.h.alerts()[0]["since"]
        self.assertEqual(self.run_for(90, cpu=95.0), ["cpu:critical"])
        self.assertEqual(self.h.alerts()[0]["since"], since)
        self.assertEqual(self.run_for(90, cpu=70.0), ["cpu:warning"])  # just under the limit: not over yet
        self.assertEqual(self.run_for(90, cpu=60.0), [])

    def test_others(self) -> None:
        self.assertEqual(self.run_for(60, temperature=72.0, ram=93.0, disk=0.4),
                         ["temperature:warning", "ram:critical", "disk:critical"])
        self.assertEqual(self.run_for(60, disk=2.1), ["disk:warning"])
        self.assertEqual(self.run_for(60, disk=2.3), [])

    def test_settings(self) -> None:
        self.run_for(60, ram=75.0)
        self.assertEqual(self.h.alerts(), [])
        self.h.update({"ram_percent": 70})  # judged at once
        self.assertEqual([a["id"] for a in self.h.alerts()], ["ram"])
        self.h.update({"enabled": False})
        self.assertEqual(self.h.alerts(), [])
        for bad in ({"ram_percent": 99}, {"cpu_percent": "x"}, {"cpu_percent": True}, {"enabled": 1}, {"other": 1},
                    {"disk_free_gb": float("nan")}):
            with self.assertRaises(ValueError, msg=bad):
                self.h.update(bad)
        self.cfg["health.temperature_c"] = "hot"  # a file edited by hand
        self.assertEqual(self.h.settings()["temperature_c"], 70)


class Usage(unittest.TestCase):
    def test_features(self) -> None:
        for cmd, unit, want in (
            ("mpv --no-video --script-opts=ytdl_hook-ytdl_path=/usr/local/bin/yt-dlp", "/system.slice/audio-player-mpv.service", "player"),
            ("/usr/bin/python3 /opt/rpi-audio-player/scripts/codec_tap.py", "/system.slice/audio-player-mpv.service", "outputs"),
            ("/usr/bin/ffmpeg -i /run/audio-player/record.mka /media/usb/a.mp3.part", "/system.slice/audio-player-backend.service", "recording"),
            ("ffmpeg -af ebur128=peak=sample -f null -", "/system.slice/audio-player-backend.service", "loudness"),
            ("/usr/bin/python3 -m uvicorn backend.main:app", "/system.slice/audio-player-backend.service", "web"),
            ("/usr/local/bin/bluealsa -p a2dp-source", "/system.slice/bluealsa.service", "bluetooth"),
            ("arecord -q -D safydo_fm_dabboard", "/system.slice/audio-player-radio-capture.service", "fm"),
            ("/usr/sbin/sshd", "/system.slice/ssh.service", "system"),
        ):
            self.assertEqual(usage.feature_of(cmd, unit), want, cmd)

    def test_odd_process_names(self) -> None:
        self.assertEqual(usage._ticks("12 (a) b (c) S 1 1 1 0 -1 0 0 0 0 0 30 12 0 0"), 42)

    def test_real(self) -> None:
        rows = usage.measure(0.2, ["equalizer"])
        self.assertTrue({r["id"] for r in rows} <= set(usage.FEATURES))
        self.assertTrue(all(0 <= r["cpu"] <= 105 for r in rows))
        self.assertTrue({f for _, f in usage.THREADS} <= set(usage.FEATURES))


class Mqtt(unittest.TestCase):
    ALERT = {"id": "ram", "name": "Memory", "level": "warning", "value": 86.0, "limit": 85, "unit": "%", "since": 1, "text": "86 %"}

    def setUp(self) -> None:
        self.status = {"health": []}
        self.b = mqtt_bridge.MqttBridge.__new__(mqtt_bridge.MqttBridge)
        self.b.status_fn = lambda: self.status
        self.b._state, self.b._alerts, self.b._counts = None, {}, {"published": 0, "received": 0}
        self.b.base = lambda s: "safydo/box"
        self.s = json.loads(json.dumps(mqtt_bridge.DEFAULTS))

    def publish(self) -> dict:
        client = mock.Mock()
        self.b._publish_state(client, self.s, False)
        return {c.args[0].removeprefix("safydo/box/"): c.args[1] for c in client.publish.call_args_list}

    def test_begins_and_ends_once(self) -> None:
        first = self.publish()
        self.assertEqual((first["state/health"], first["state/alerts"]), ("ok", ""))
        self.assertNotIn("alert", first)
        self.status = {"health": [self.ALERT]}
        out = self.publish()
        self.assertEqual(out["state/health"], "warning")
        self.assertEqual(json.loads(out["alert"])["level"], "warning")
        self.assertEqual(self.publish(), {})
        self.status = {"health": [{**self.ALERT, "level": "critical"}]}
        self.assertEqual(json.loads(self.publish()["alert"])["level"], "critical")
        self.status = {"health": []}
        self.assertEqual(json.loads(self.publish()["alert"])["level"], "ok")

    def test_switched_off(self) -> None:
        self.s["alerts"] = False
        self.status = {"health": [self.ALERT]}
        out = self.publish()
        self.assertFalse([t for t in out if "health" in t or "alert" in t])
        self.assertNotIn("health", json.loads(out["status"]))
        off = mqtt_bridge.ha_configs(self.s, "safydo/box", "box")
        self.s["alerts"] = True
        on = mqtt_bridge.ha_configs(self.s, "safydo/box", "box")
        self.assertEqual(len(on) - len(off), 2)


if __name__ == "__main__":
    unittest.main()
