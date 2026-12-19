import type { Stream } from "../types";

/**
 * Station lists for the StreamJockey apps. All three (Android, both ESP32
 * players) read the same stations.json: an array of
 * {title, url, disable, favorite, genre}, every key present. The Android app
 * skips keys it doesn't know, so its file also carries the audio details
 * (codec, bitrate, sample_rate, added_at). The ESP32 file leaves them out: no
 * firmware reads them, and the players parse the whole file in scarce RAM.
 *
 * The ESP32 firmware copies each field into a fixed C buffer with strlcpy,
 * which cuts at a byte, so an over-long URL becomes a broken one and a long
 * title can end in half a UTF-8 character. Its export is fitted to the smaller
 * of the two boards (T-Embed and XIAO, checked 2026-12-02):
 *   url < 256 bytes (T-Embed StationCacheEntry.url / cmdUrl[256]) → skipped otherwise
 *   title ≤ 63 bytes (name[64]), genre ≤ 31 bytes (XIAO playerState.genre[32])
 *   at most 200 stations (T-Embed MAX_STATIONS)
 *   no '|' or line breaks in title/genre ('|' is their SSE field separator)
 */

export interface ExportStation {
  title: string;
  url: string;
  disable: boolean;
  favorite: boolean;
  genre: string;
  /** Android file only, and only when known. */
  codec?: string;
  bitrate?: number;
  sample_rate?: number;
  added_at?: string;
}

export interface ExportResult {
  stations: ExportStation[];
  notes: string[];
}

const ESP32_MAX_STATIONS = 200;
const ESP32_URL_BYTES = 255;
const ESP32_TITLE_BYTES = 63;
const ESP32_GENRE_BYTES = 31;

const encoder = new TextEncoder();
const bytes = (s: string) => encoder.encode(s).length;

/** Cut to at most `max` UTF-8 bytes, never inside a character. */
export function fitBytes(s: string, max: number): string {
  if (bytes(s) <= max) return s;
  let out = "";
  for (const ch of s) {
    if (bytes(out + ch) > max) break;
    out += ch;
  }
  return out.trimEnd();
}

const tidy = (s: string) => s.replace(/[\r\n|]+/g, " ").replace(/\s+/g, " ").trim();

const base = (s: Stream): ExportStation => ({
  title: s.name.trim(),
  url: s.url.trim(),
  disable: Boolean(s.disabled),
  favorite: Boolean(s.favorite),
  genre: (s.genre || "").trim(),
});

/** StreamJockey Android app: the whole list, nothing to fit. */
export function toAndroid(streams: Stream[]): ExportResult {
  const stations = streams.map((s) => ({
    ...base(s),
    ...(s.codec ? { codec: s.codec } : {}),
    ...(s.bitrate ? { bitrate: s.bitrate } : {}),
    ...(s.sample_rate ? { sample_rate: s.sample_rate } : {}),
    ...(s.added_at ? { added_at: s.added_at } : {}),
  }));
  return { stations, notes: [] };
}

/** StreamJockey ESP32 players: fitted to the firmware's buffers. */
export function toEsp32(streams: Stream[]): ExportResult {
  const notes: string[] = [];
  let shortened = 0;
  const usable: { order: number; st: ExportStation }[] = [];
  const skipped: string[] = [];

  streams.forEach((s, order) => {
    const st = base(s);
    if (!/^https?:\/\//i.test(st.url)) {
      skipped.push(`${tidy(st.title)} (not an http/https link)`);
      return;
    }
    if (bytes(st.url) > ESP32_URL_BYTES) {
      skipped.push(`${tidy(st.title)} (link longer than ${ESP32_URL_BYTES} bytes)`);
      return;
    }
    const title = fitBytes(tidy(st.title), ESP32_TITLE_BYTES) || "Unknown";
    const genre = fitBytes(tidy(st.genre), ESP32_GENRE_BYTES);
    if (title !== st.title || genre !== st.genre) shortened++;
    usable.push({ order, st: { ...st, title, genre } });
  });

  let kept = usable;
  if (usable.length > ESP32_MAX_STATIONS) {
    // Over the cap: favourites first, then the rest, disabled last; the
    // survivors keep the list's own order (the players index by position).
    const rank = (x: { st: ExportStation }) => (x.st.disable ? 2 : x.st.favorite ? 0 : 1);
    kept = [...usable]
      .sort((a, b) => rank(a) - rank(b) || a.order - b.order)
      .slice(0, ESP32_MAX_STATIONS)
      .sort((a, b) => a.order - b.order);
    notes.push(`${usable.length - kept.length} left out: the players hold at most ${ESP32_MAX_STATIONS} (favourites kept first)`);
  }
  if (skipped.length) notes.push(`skipped ${skipped.length}: ${skipped.join("; ")}`);
  if (shortened) notes.push(`${shortened} names or genres shortened to fit`);
  return { stations: kept.map((k) => k.st), notes };
}
