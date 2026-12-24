# Same stations on two SAFYDO boxes

**Settings → Sources → Same stations on another SAFYDO.** Type the other box's address and switch it on,
**on one box only**. From then on a station added, edited, hidden, moved or deleted on either box follows
on the other within about 20 seconds, with its logo.

Use the box that can reach the other one. Two boxes behind different routers often see each other in one
direction only; that is enough, because the box that does the work reads the other's list and writes the
result back. The `.local` name works inside one network; across two, use the IP address.

## What is synced

| Synced | Per box |
|---|---|
| name, address, genre, category, website, colour, logo, e-paper logo, hidden, order | codec, bitrate, sample rate (each box measures its own; gaps are filled) |
| favorites, only with "Favorites too" on | everything else in Settings, links, playlists, FM stations |

## Rules

- **First sync: nothing is deleted.** Both boxes get every station from both lists. Where the same station
  differs, the box that does the work wins; empty fields are filled from the other.
- Later, a station missing on one box was deleted there, and is deleted on the other too. If it was edited on
  the other box meanwhile, it stays.
- Edited on both between two syncs: the box that does the work wins, field by field.
- **More than 10 % of the stations (at least 6) deleted at once** stops the sync, and Settings asks: delete on
  both, or bring them back.
- A new SD card in the other box, or an empty list, counts as a first sync.
- The other box off or away: nothing happens, and the changes are merged when it is back.
- A web login on the other box blocks the sync (Settings says so).

## Inside

`backend/services/station_sync.py`. Every 20 s the working box asks `GET /api/stations/sync/list?rev=…`; the
answer has no list while nothing changed, and nothing is written to the SD card. A change is merged three-way
against the last agreed list (`/var/lib/audio-player/station_sync.json`) and written to the other box first
(`PUT`, refused with 409 if its list changed meanwhile), then here. Logos follow by content name and are
checked like an upload. Only addresses on the home network are contacted, and redirects are not followed.

Settings: `station_sync.enabled | host | favorites` in `player.yaml`. Tests: `tests/test_station_sync.py`.

An open **Edit stations** window can't undo a sync: stations that arrived after it was opened are kept on save.
