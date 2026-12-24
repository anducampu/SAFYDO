# Warnings and what uses the most

With many features on, a small Pi can run short. Safydo says so before the sound suffers.

## Icons

Left of **Live** in the header, only while something is over its limit: processor, temperature, memory, main
drive. Yellow at the limit you set, red where trouble starts. Pointing at one (or a tap) explains it and lists the
features that use the most right now, each with a way to its settings.

| Warning | Yellow (default) | Red | Measured |
|---|---|---|---|
| Processor | 75 % | 90 % | all cores together, average of a minute |
| Temperature | 70 °C | 80 °C, where the Pi slows itself down | average of 30 s |
| Memory in use | 85 % | 92 % (under 40 MB left of 512) | average of 30 s |
| Main drive, free | 2 GB | 0.5 GB | the drive Safydo runs from: SD card, eMMC or SSD |

A warning ends a little under its limit, so it doesn't flicker. The first two minutes after a start don't count for
the processor.

Settings → System: the yellow limits, all warnings on or off, and **What uses the most** for every feature.

## MQTT

With MQTT on, **Send warnings over MQTT** (on by default, also in the MQTT tab): see [mqtt.md](mqtt.md).

## Inside

- `backend/services/health.py`: one thread, every 5 s, four reads from `/proc`, `/sys` and `statvfs`; no process is started.
- `backend/services/usage.py`: measures for 1.5 s, only when asked. Processes by processor time and own memory
  (`RssAnon` + a third of `VmSwap`, which is zram), grouped by feature; the backend's threads by name, because the LED
  meters and the LCD plate run inside it. What the player does for the equalizer or the meters can't be split: its row says what is on.
- `GET /api/system/health[?usage=true]`, `PUT /api/system/health {enabled, cpu_percent, temperature_c, ram_percent, disk_free_gb}`;
  section `health` in player.yaml. Tests: `python3 -m unittest tests.test_health`.
