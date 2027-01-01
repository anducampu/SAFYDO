"""The speaker's own volume over D-Bus: transports that come and go.

Run from the repo root: python3 -m unittest tests.test_volume_hw
"""

from __future__ import annotations

import unittest
from types import SimpleNamespace
from unittest import mock

from backend.services import dbus_bluez as bus
from backend.services import volume_hw as vol

MAC = "02:00:00:00:00:01"
DEV = "/org/bluez/hci0/dev_02_00_00_00_00_01"


class Volume(unittest.TestCase):
    def setUp(self) -> None:
        self.now = 1000.0
        self.transports: dict[str, dict] = {}
        bus.volume_cache.clear()
        vol._path_cache.clear()
        vol._remote_volume_cache.clear()

        def get(path, _iface, prop, bus_name=""):
            return self.transports[path][prop]  # KeyError = the D-Bus error

        def put(path, _iface, prop, _sig, value, bus_name=""):
            self.transports[path][prop] = value

        for target, name, value in (
            (bus, "available", lambda: True), (bus, "ensure_listener", lambda: None), (bus, "listener_alive", lambda: False),
            (bus, "managed_objects", lambda: {p: {bus.TRANSPORT: v} for p, v in self.transports.items()}),
            (bus, "get_property", get), (bus, "set_property", put), (vol.time, "monotonic", lambda: self.now),
        ):
            patch = mock.patch.object(target, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def test_scale(self) -> None:
        for ui in range(101):
            self.assertEqual(vol.hw_to_ui(vol.ui_to_hw(ui)), ui)

    def test_read_and_write(self) -> None:
        self.transports[f"{DEV}/fd3"] = {"Volume": 64}
        self.assertEqual(vol.read_hw_volume(MAC), 50)
        self.assertTrue(vol.set_hw_volume(MAC.lower(), 100))
        self.assertEqual(vol.read_hw_volume(MAC), 100)
        self.assertFalse(vol.set_hw_volume("02:00:00:00:00:02", 10))

    def test_reconnect_gives_a_new_transport(self) -> None:
        self.transports[f"{DEV}/sep1/fd0"] = {"Volume": 127}
        self.assertEqual(vol.read_hw_volume(MAC), 100)
        self.transports = {f"{DEV}/sep1/fd1": {"Volume": 0}}
        vol.read_hw_volume(MAC)  # finds the old one gone
        self.assertEqual(vol.read_hw_volume(MAC), 0)

    def test_speaker_without_remote_volume(self) -> None:
        self.assertIsNone(vol.speaker_has_remote_volume(MAC))
        self.now += 20
        self.transports[f"{DEV}/fd0"] = {}
        self.assertIs(vol.speaker_has_remote_volume(MAC), False)

    def test_signals(self) -> None:
        path = f"{DEV}/fd0"
        msg = SimpleNamespace(header=SimpleNamespace(fields={1: path}), body=(bus.TRANSPORT, {"Volume": ("q", 12)}, []))
        bus._on_changed(msg)
        self.assertEqual(bus.volume_cache[path][1], 12)
        bus._on_removed(SimpleNamespace(body=(DEV, ["org.bluez.Device1"])))
        self.assertEqual(bus.volume_cache, {})
        bus._on_changed(SimpleNamespace(header=msg.header, body=()))  # nonsense is ignored


if __name__ == "__main__":
    unittest.main()
