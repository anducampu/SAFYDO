import type { Stream } from "../types";

export type StationSort =
  | "list"
  | "name-asc"
  | "name-desc"
  | "genre"
  | "bitrate-desc"
  | "bitrate-asc"
  | "rate-desc"
  | "rate-asc"
  | "newest"
  | "oldest";

export const SORTS: { id: StationSort; label: string }[] = [
  { id: "list", label: "My order" },
  { id: "name-asc", label: "Name A–Z" },
  { id: "name-desc", label: "Name Z–A" },
  { id: "genre", label: "Genre A–Z" },
  { id: "newest", label: "Latest added" },
  { id: "oldest", label: "First added" },
  { id: "bitrate-desc", label: "Bitrate, highest first" },
  { id: "bitrate-asc", label: "Bitrate, lowest first" },
  { id: "rate-desc", label: "Sample rate, highest first" },
  { id: "rate-asc", label: "Sample rate, lowest first" },
];

/** Stations whose value isn't known yet can be picked too. */
export const UNKNOWN = "unknown";

export interface StationFilterState {
  sort: StationSort;
  codecs: string[];
  bitrates: string[];
  rates: string[];
}

export const NO_FILTER: StationFilterState = { sort: "list", codecs: [], bitrates: [], rates: [] };

export type Facet = "codecs" | "bitrates" | "rates";

const BITRATES: { id: string; label: string; max: number }[] = [
  { id: "b64", label: "Up to 64", max: 64 },
  { id: "b96", label: "65–96", max: 96 },
  { id: "b128", label: "97–128", max: 128 },
  { id: "b192", label: "129–192", max: 192 },
  { id: "b320", label: "193–320", max: 320 },
  { id: "bmax", label: "Over 320", max: Infinity },
];

/** 44100 → "44.1 kHz", 22050 → "22.05 kHz" */
export const formatRate = (hz: number) => `${Number((hz / 1000).toFixed(3))} kHz`;

/** "AAC · 128 kbps · 44.1 kHz", with whatever is known. */
export function audioSummary(s: Pick<Stream, "codec" | "bitrate" | "sample_rate">): string {
  return [s.codec, s.bitrate ? `${s.bitrate} kbps` : null, s.sample_rate ? formatRate(s.sample_rate) : null]
    .filter(Boolean)
    .join(" · ");
}

const valueOf: Record<Facet, (s: Stream) => string> = {
  codecs: (s) => s.codec || UNKNOWN,
  bitrates: (s) => (s.bitrate ? BITRATES.find((b) => s.bitrate! <= b.max)!.id : UNKNOWN),
  rates: (s) => (s.sample_rate ? String(s.sample_rate) : UNKNOWN),
};

function labelOf(facet: Facet, id: string): string {
  if (id === UNKNOWN) return "Unknown";
  if (facet === "bitrates") return BITRATES.find((b) => b.id === id)?.label ?? id;
  return facet === "rates" ? formatRate(Number(id)) : id;
}

function rank(facet: Facet, id: string): number {
  if (id === UNKNOWN) return Infinity;
  if (facet === "bitrates") return BITRATES.findIndex((b) => b.id === id);
  return facet === "rates" ? Number(id) : 0;
}

/** The values present in [streams], with counts. A picked one stays listed at 0, so it can be unpicked. */
export function facetOptions(streams: Stream[], facet: Facet, picked: string[]) {
  const counts = new Map<string, number>(picked.map((id) => [id, 0]));
  for (const s of streams) {
    const id = valueOf[facet](s);
    counts.set(id, (counts.get(id) ?? 0) + 1);
  }
  return Array.from(counts, ([id, count]) => ({ id, count, label: labelOf(facet, id) })).sort(
    (a, b) => rank(facet, a.id) - rank(facet, b.id) || a.label.localeCompare(b.label)
  );
}

const byName = (a: Stream, b: Stream) => a.name.localeCompare(b.name, undefined, { sensitivity: "base", numeric: true });

/** Unknown values go last, whichever way the known ones run. */
const byNumber = (get: (s: Stream) => number | undefined, dir: 1 | -1) => (a: Stream, b: Stream) => {
  const x = get(a);
  const y = get(b);
  if (!x || !y) return (x ? 0 : 1) - (y ? 0 : 1) || byName(a, b);
  return (x - y) * dir || byName(a, b);
};

/** Stations from before `added_at` existed count as the oldest, in list order (new ones are appended). */
function byAdded(streams: Stream[]): Stream[] {
  return streams
    .map((s, i) => ({ s, i, at: s.added_at ?? "" }))
    .sort((a, b) => (a.at < b.at ? -1 : a.at > b.at ? 1 : a.i - b.i))
    .map((x) => x.s);
}

/** Within one group any picked value matches; the groups all have to. Sorting leaves [streams] as it is. */
export function applyFilter(streams: Stream[], f: StationFilterState): Stream[] {
  const match = (facet: Facet, s: Stream) => f[facet].length === 0 || f[facet].includes(valueOf[facet](s));
  const kept = streams.filter((s) => match("codecs", s) && match("bitrates", s) && match("rates", s));
  switch (f.sort) {
    case "name-asc":
      return kept.sort(byName);
    case "name-desc":
      return kept.sort((a, b) => byName(b, a));
    case "genre":
      return kept.sort((a, b) => a.genre.localeCompare(b.genre) || byName(a, b));
    case "bitrate-desc":
      return kept.sort(byNumber((s) => s.bitrate, -1));
    case "bitrate-asc":
      return kept.sort(byNumber((s) => s.bitrate, 1));
    case "rate-desc":
      return kept.sort(byNumber((s) => s.sample_rate, -1));
    case "rate-asc":
      return kept.sort(byNumber((s) => s.sample_rate, 1));
    case "oldest":
      return byAdded(kept);
    case "newest":
      return byAdded(kept).reverse();
    default:
      return kept;
  }
}

/** How many settings differ from "everything, in my order". */
export const activeCount = (f: StationFilterState) =>
  f.codecs.length + f.bitrates.length + f.rates.length + (f.sort === "list" ? 0 : 1);
