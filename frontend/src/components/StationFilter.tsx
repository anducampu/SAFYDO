import { X } from "lucide-react";
import { useMemo } from "react";
import {
  facetOptions,
  SORTS,
  type Facet,
  type StationFilterState,
  type StationSort,
} from "../lib/stationFilter";
import type { Stream } from "../types";

interface Props {
  streams: Stream[];
  value: StationFilterState;
  onChange: (next: StationFilterState) => void;
  genres: string[];
  /** The same genre the chips under the search box pick. */
  genre: string | null;
  onGenre: (g: string | null) => void;
  active: number;
  onClear: () => void;
}

const selectCls =
  "w-full rounded-lg border border-white/10 bg-surface-2 px-2.5 py-1.5 text-sm outline-none focus:border-[var(--accent)]";

const FACETS: { id: Facet; title: string }[] = [
  { id: "codecs", title: "Audio codec" },
  { id: "bitrates", title: "Bitrate (kbps)" },
  { id: "rates", title: "Sample rate" },
];

/** Sort and filter for My stations, opened by the Filter button. */
export function StationFilter({ streams, value, onChange, genres, genre, onGenre, active, onClear }: Props) {
  const facets = useMemo(
    () => FACETS.map((f) => ({ ...f, options: facetOptions(streams, f.id, value[f.id]) })),
    [streams, value]
  );
  const missing = streams.filter((s) => !s.codec).length;

  const toggle = (facet: Facet, id: string) => {
    const picked = value[facet];
    onChange({ ...value, [facet]: picked.includes(id) ? picked.filter((x) => x !== id) : [...picked, id] });
  };

  return (
    <div id="station-filter" className="mb-3 space-y-3 rounded-xl border border-white/10 bg-black/20 p-3">
      <div className="grid gap-3 sm:grid-cols-2">
        <label className="block space-y-1">
          <span className="text-xs text-mist">Sort by</span>
          <select
            value={value.sort}
            onChange={(e) => onChange({ ...value, sort: e.target.value as StationSort })}
            className={selectCls}
          >
            {SORTS.map((s) => (
              <option key={s.id} value={s.id}>
                {s.label}
              </option>
            ))}
          </select>
        </label>
        <label className="block space-y-1">
          <span className="text-xs text-mist">Genre</span>
          <select value={genre ?? ""} onChange={(e) => onGenre(e.target.value || null)} className={selectCls}>
            <option value="">All genres</option>
            {genres.map((g) => (
              <option key={g} value={g}>
                {g}
              </option>
            ))}
          </select>
        </label>
      </div>

      {facets.map((f) => (
        <div key={f.id} role="group" aria-label={f.title}>
          <p className="mb-1 text-xs text-mist">{f.title}</p>
          <div className="flex flex-wrap gap-1.5">
            {f.options.map((o) => {
              const on = value[f.id].includes(o.id);
              return (
                <button
                  key={o.id}
                  type="button"
                  aria-pressed={on}
                  onClick={() => toggle(f.id, o.id)}
                  className={`rounded-full px-2.5 py-1 text-xs font-medium transition-colors ${
                    on ? "text-white" : "bg-white/5 text-mist hover:text-white"
                  }`}
                  style={on ? { background: "color-mix(in srgb, var(--accent) 40%, transparent)" } : undefined}
                >
                  {o.label} <span className="opacity-60">{o.count}</span>
                </button>
              );
            })}
          </div>
        </div>
      ))}

      {(missing > 0 || active > 0) && (
        <div className="flex items-end justify-between gap-3">
          <p className="text-[11px] text-mist">
            {missing > 0 &&
              `${missing} ${missing === 1 ? "station has" : "stations have"} no audio details yet. Run Settings → Sources → Check stations to read them.`}
          </p>
          {active > 0 && (
            <button
              type="button"
              onClick={onClear}
              className="flex shrink-0 items-center gap-1 rounded-lg bg-white/5 px-2.5 py-1.5 text-xs text-mist hover:bg-white/10 hover:text-white"
            >
              <X className="h-3 w-3" /> Clear
            </button>
          )}
        </div>
      )}
    </div>
  );
}
