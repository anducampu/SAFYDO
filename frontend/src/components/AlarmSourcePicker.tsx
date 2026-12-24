import { Loader2, Search, X } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { AlarmSource, FileSearchResult } from "../types";

export const CHIME: AlarmSource = { type: "chime", name: "Chime" };
export const field = "w-full rounded-lg bg-white/5 px-3 py-2 text-sm text-white [color-scheme:dark]";

type Item = { id: string; name: string };
/** What this box can play now; null: not there (no tuner, panel off, nothing in it). */
export interface Sources {
  favorites: Item[];
  stations: Item[];
  fm: { khz: number; presets: { name: string; frequency_khz: number }[] } | null;
  links: { links: Item[]; playlists: Item[] } | null;
  /** Links that are or may be live: no length, not a playlist. */
  live: Item[];
  files: { drives: string[]; playlists: Item[] } | null;
}

/** Read once when the form opens. */
export async function loadSources(): Promise<Sources> {
  const quiet = <T,>(p: Promise<T>, none: T) => p.catch(() => none);
  const [streams, radio, config, links, drives, playlists] = await Promise.all([
    quiet(api.streams(false), []),
    quiet(api.radio(), null),
    quiet(api.getConfig(), null),
    quiet(api.links(), null),
    quiet(api.filesSources(), []),
    quiet(api.filePlaylists().then((f) => f.playlists), []),
  ]);
  const item = (s: { id: string; name: string }): Item => ({ id: s.id, name: s.name });
  const mounted = drives.filter((d) => d.mounted).map((d) => d.id);
  return {
    favorites: streams.filter((s) => s.favorite).map(item),
    stations: streams.filter((s) => !s.favorite).map(item),
    fm: radio && (radio.state === "ready" || radio.state === "playing") ? { khz: radio.frequency_khz, presets: radio.presets } : null,
    links:
      config?.modules?.links !== false && links && links.links.length + links.playlists.length > 0
        ? { links: links.links.map((l) => ({ id: l.id, name: l.title || l.url })), playlists: links.playlists.map(item) }
        : null,
    live:
      config?.modules?.links === false
        ? []
        : (links?.links ?? []).filter((l) => !l.duration && !l.playlist_count).map((l) => ({ id: l.id, name: l.title || l.url })),
    files:
      config?.modules?.files !== false && mounted.length + playlists.length > 0 ? { drives: mounted, playlists: playlists.map(item) } : null,
  };
}

type Kind = "station" | "fm" | "link" | "file" | "chime";
const KINDS: { id: Kind; label: string }[] = [
  { id: "station", label: "Station" },
  { id: "fm", label: "FM radio" },
  { id: "link", label: "Web link" },
  { id: "file", label: "File" },
  { id: "chime", label: "Chime" },
];
const kindOf = (s: AlarmSource | null): Kind =>
  !s || s.type === "station" ? "station" : s.type === "radio" ? "fm" : s.type === "chime" ? "chime" : s.type.startsWith("link") ? "link" : "file";

type PickProps = { sources: Sources; value: AlarmSource | null; onChange: (s: AlarmSource | null) => void; label: string };
type ListType = "station" | "link" | "link_playlist";

function ListPick({ groups, value, onChange, label }: Omit<PickProps, "sources"> & { groups: { label: string; type: ListType; items: Item[] }[] }) {
  const all = groups.flatMap((g) => g.items.map((i): AlarmSource => ({ type: g.type, id: i.id, name: i.name })));
  const key = (s: AlarmSource | null) => (s && "id" in s ? `${s.type}:${s.id}` : "");
  const known = all.some((s) => key(s) === key(value));
  return (
    <select aria-label={label} className={field} value={key(value)} onChange={(e) => onChange(all.find((s) => key(s) === e.target.value) ?? null)}>
      {!value && <option value="">Choose…</option>}
      {value && !known && <option value={key(value)}>{value.name} (not found)</option>}
      {groups.map(
        (g) =>
          g.items.length > 0 && (
            <optgroup key={g.label} label={g.label}>
              {g.items.map((i) => (
                <option key={i.id} value={`${g.type}:${i.id}`}>
                  {i.name}
                </option>
              ))}
            </optgroup>
          ),
      )}
    </select>
  );
}

function FmPick({ sources, value, onChange, label }: PickProps) {
  const presets = sources.fm?.presets ?? [];
  const khz = value?.type === "radio" ? value.frequency_khz : null;
  const [text, setText] = useState(khz ? String(khz / 1000) : "");
  const set = (n: number | null) =>
    onChange(
      n === null
        ? null
        : { type: "radio", frequency_khz: n, name: `${presets.find((p) => p.frequency_khz === n)?.name || `${n / 1000} MHz`} (FM)` },
    );
  return (
    <div className="flex items-center gap-2">
      <input
        aria-label={`${label}: frequency in MHz`}
        inputMode="decimal"
        placeholder="93.5"
        className={`${field} !w-24 shrink-0`}
        value={text}
        onChange={(e) => {
          setText(e.target.value);
          const mhz = Number(e.target.value.replace(",", "."));
          set(mhz >= 87.5 && mhz <= 108 ? Math.round(mhz * 100) * 10 : null);
        }}
      />
      <span className="shrink-0 text-xs text-mist">MHz</span>
      {presets.length > 0 && (
        <select
          aria-label={`${label}: preset`}
          className={field}
          value={presets.some((p) => p.frequency_khz === khz) ? String(khz) : ""}
          onChange={(e) => {
            const n = Number(e.target.value);
            setText(String(n / 1000));
            set(n);
          }}
        >
          <option value="" disabled>
            Presets…
          </option>
          {presets.map((p) => (
            <option key={p.frequency_khz} value={p.frequency_khz}>
              {p.name} ({p.frequency_khz / 1000})
            </option>
          ))}
        </select>
      )}
    </div>
  );
}

const SHOWN = 40;

/** Search only: a drive can hold thousands. */
function FilePick({ sources, value, onChange, label }: PickProps) {
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<{ results: FileSearchResult[]; total: number } | null>(null);
  const [error, setError] = useState<string | null>(null);
  const seq = useRef(0);
  const q = query.trim();
  const drives = sources.files?.drives ?? [];
  const driveKey = drives.join("\n");

  useEffect(() => {
    const mine = ++seq.current;
    setFound(null);
    setError(null);
    if (!q) return;
    const t = setTimeout(() => {
      Promise.all(driveKey.split("\n").filter(Boolean).map((d) => api.filesSearch(d, "", q)))
        .then((all) => {
          if (mine === seq.current)
            setFound({ results: all.flatMap((r) => r.results.slice(0, SHOWN)), total: all.reduce((n, r) => n + r.total, 0) });
        })
        .catch((e) => mine === seq.current && setError(e instanceof Error ? e.message : "Search failed"));
    }, 200);
    return () => clearTimeout(t);
  }, [q, driveKey]);

  if (value) {
    return (
      <div className="flex items-center gap-2 rounded-lg bg-white/5 px-3 py-2 text-sm text-white">
        <span className="min-w-0 flex-1 truncate">
          {value.name}
          {value.type === "file_playlist" && <span className="text-xs text-mist"> · playlist</span>}
        </span>
        <button type="button" aria-label="Choose another file" onClick={() => onChange(null)} className="shrink-0 text-mist hover:text-white">
          <X className="h-4 w-4" />
        </button>
      </div>
    );
  }
  const playlists = (sources.files?.playlists ?? []).filter((p) => p.name.toLowerCase().includes(q.toLowerCase()));
  const row = "block w-full rounded-md px-2 py-1.5 text-left hover:bg-white/10";
  return (
    <div>
      <div className="relative">
        <Search className="pointer-events-none absolute left-3 top-2.5 h-4 w-4 text-mist" />
        <input
          aria-label={`${label}: search files`}
          placeholder="Search files by name…"
          className={`${field} pl-9`}
          value={query}
          onChange={(e) => setQuery(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && e.preventDefault()}
        />
      </div>
      {(q || playlists.length > 0) && (
        <div className="mt-1 max-h-52 overflow-y-auto rounded-lg bg-black/20 p-1 text-sm text-white">
          {playlists.map((p) => (
            <button key={p.id} type="button" className={row} onClick={() => onChange({ type: "file_playlist", id: p.id, name: p.name })}>
              {p.name} <span className="text-xs text-mist">· playlist</span>
            </button>
          ))}
          {found?.results.map((f) => (
            <button key={f.path} type="button" className={row} onClick={() => onChange({ type: "file", id: f.path, name: f.name })}>
              <span className="block truncate">{f.name}</span>
              {f.folder && <span className="block truncate text-xs text-mist">{f.folder}</span>}
            </button>
          ))}
          {q && !found && !error && <Loader2 className="m-2 h-4 w-4 animate-spin text-mist" />}
          {found && found.total === 0 && playlists.length === 0 && <p className="px-2 py-1.5 text-xs text-mist">Nothing with that name.</p>}
          {found && found.total > found.results.length && (
            <p className="px-2 py-1.5 text-xs text-mist">{found.total} found. Type more to narrow it down.</p>
          )}
        </div>
      )}
      {error && <p className="mt-1 text-xs text-red-300">{error}</p>}
    </div>
  );
}

/** What an alarm plays: first the kind (only those this box has), then which. */
export function AlarmSourcePicker({
  sources,
  value,
  onChange,
  label,
  liveOnly = false,
}: {
  sources: Sources | null;
  value: AlarmSource | null;
  onChange: (s: AlarmSource | null) => void;
  label: string;
  /** For a recording: only what is broadcast live. */
  liveOnly?: boolean;
}) {
  const [kind, setKind] = useState<Kind>(kindOf(value));
  const there = (k: Kind) => {
    if (k === kind || k === "station") return true;
    if (k === "fm") return Boolean(sources?.fm);
    if (k === "link") return liveOnly ? Boolean(sources?.live.length) : Boolean(sources?.links);
    return !liveOnly && (k === "chime" || Boolean(sources?.files));
  };

  const pick = (k: Kind) => {
    if (k === kind) return;
    setKind(k);
    if (k === "chime") onChange(CHIME);
    else if (k === "fm" && sources?.fm) {
      const { khz, presets } = sources.fm;
      onChange({ type: "radio", frequency_khz: khz, name: `${presets.find((p) => p.frequency_khz === khz)?.name || `${khz / 1000} MHz`} (FM)` });
    } else onChange(null);
  };

  const props = sources && { sources, value, onChange, label };
  return (
    <div role="group" aria-label={label} className="space-y-1.5 text-xs text-mist">
      <p>{label}</p>
      <div className="flex flex-wrap gap-1.5">
        {KINDS.filter((k) => there(k.id)).map((k) => (
          <button
            key={k.id}
            type="button"
            aria-pressed={kind === k.id}
            onClick={() => pick(k.id)}
            className={`rounded-lg px-3 py-1.5 ${kind === k.id ? "bg-[var(--accent)] text-white" : "bg-white/5 hover:text-white"}`}
          >
            {k.label}
          </button>
        ))}
      </div>
      {!props ? (
        <Loader2 className="h-4 w-4 animate-spin" />
      ) : kind === "station" ? (
        <ListPick
          {...props}
          groups={[
            { label: "Favorites", type: "station", items: props.sources.favorites },
            { label: "Stations", type: "station", items: props.sources.stations },
          ]}
        />
      ) : kind === "link" ? (
        <ListPick
          {...props}
          groups={liveOnly ? [{ label: "Live links", type: "link", items: props.sources.live }] : [
            { label: "Links", type: "link", items: props.sources.links?.links ?? [] },
            { label: "Playlists", type: "link_playlist", items: props.sources.links?.playlists ?? [] },
          ]}
        />
      ) : kind === "fm" ? (
        <FmPick {...props} />
      ) : kind === "file" ? (
        <FilePick {...props} />
      ) : (
        <p>Two soft bells, made on the box. Needs no internet.</p>
      )}
    </div>
  );
}
