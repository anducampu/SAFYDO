# Software update

Settings → System → **Software update**. *Check for updates* asks GitHub for the newest version and shows what is new. Nothing is downloaded or installed until you press **Install** and confirm. The box never looks by itself.

## What happens

1. The exact commit whose notes you saw is downloaded over HTTPS and unpacked beside the running version (`/var/lib/audio-player/update/new`). Only plain files are accepted, with limits on size and count, and it must be complete and carry the announced version.
2. The running version is copied to `update/previous`.
3. `audio-player-update.service` runs the new version's `install.sh --self-update`. That installs packages the new version needs and the box lacks. It does not upgrade the system, touch WiFi, or slim an OS that wasn't slimmed.
4. The player must answer with the new version, and the web page must open. If not within two minutes, or if the installer fails, the previous version is installed again.

Stations, equalizer presets, settings, pairings, logos and everything in `/var/lib/audio-player` stay. What was playing comes back.

After a power cut in the middle the same service goes on at the next start: it tries once more, then goes back.

An update doesn't start while something is being recorded, an alarm rings or a restore runs.

## Limits

- Going back restores SAFYDO's own files and services. Packages that were added stay.
- The trust is HTTPS plus the GitHub account: releases are not signed separately.
- Changes to the boot files need a restart; the UI says so.
- The FM transmitter's program is not on GitHub. An installed one stays as it is.
- A version from before this feature needs one update by hand (`git pull && sudo ./install.sh`).

Log: `/var/lib/audio-player/update/update.log`. By hand: `sudo ./install.sh` from a fresh clone always works.

## Publishing a version

Raise `VERSION` (date, `2026.12.23`, or `2026.12.23.2` for a second one that day) and add the same heading with notes to `CHANGELOG.md`. A box offers it only when it is higher than its own.

Options given to `install.sh` (`SAFYDO_KEEP_SERVICES`, `SWAP_POLICY`, `YTDLP`, `FMTX`, `SKIP_FSTAB_TMPFS`, the `SLIM_`
groups) are kept in `/etc/safydo-install.conf` and hold for every later run, updates included. Give one again to
change it. A box installed with such options before 2026.12.23.7 has none stored: run `install.sh` once more with them.
