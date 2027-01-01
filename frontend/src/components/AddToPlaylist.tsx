import { Check, ListPlus, Loader2, Plus, X } from "lucide-react";
import { useState } from "react";
import { api } from "../api/client";
import type { FilePlaylist } from "../types";

interface Props {
  /** Absolute paths to add, in order (one file, or a whole folder). */
  paths: string[];
  /** What is being added, for the header ("song.flac", "12 files"). */
  label: string;
  playlists: FilePlaylist[];
  onClose: () => void;
  /** Called after a change so the playlist list is read again. */
  onChanged: () => void;
}

/** Inline picker: add the given files to an existing playlist or a new one. */
export function AddToPlaylist({ paths, label, playlists, onClose, onChanged }: Props) {
  const [name, setName] = useState("");
  const [busy, setBusy] = useState<string | null>(null);
  const [done, setDone] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const addTo = async (p: FilePlaylist) => {
    setBusy(p.id);
    setError(null);
    try {
      const res = await api.addToFilePlaylist(p.id, paths);
      setDone(
        res.added === 0
          ? `Already in ${p.name}`
          : `Added ${res.added === 1 ? "1 file" : `${res.added} files`} to ${p.name}`
      );
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not add");
    } finally {
      setBusy(null);
    }
  };

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    const n = name.trim();
    if (!n) return;
    setBusy("new");
    setError(null);
    try {
      await api.createFilePlaylist(n, paths);
      setDone(`Created ${n} with ${paths.length === 1 ? "1 file" : `${paths.length} files`}`);
      setName("");
      onChanged();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not create playlist");
    } finally {
      setBusy(null);
    }
  };

  return (
    <div className="my-1 space-y-1.5 rounded-xl border border-white/10 bg-black/30 p-2">
      <div className="flex items-center gap-2">
        <ListPlus className="h-3.5 w-3.5 shrink-0 text-[var(--accent)]" />
        <span className="min-w-0 flex-1 truncate text-[11px] text-mist">Add {label} to…</span>
        <button type="button" onClick={onClose} aria-label="Close" className="rounded p-1 text-mist hover:text-white">
          <X className="h-3.5 w-3.5" />
        </button>
      </div>
      {playlists.length > 0 && (
        <ul className="max-h-40 space-y-0.5 overflow-y-auto">
          {playlists.map((p) => (
            <li key={p.id}>
              <button
                type="button"
                onClick={() => void addTo(p)}
                disabled={busy !== null}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left hover:bg-white/5 disabled:opacity-50"
              >
                {busy === p.id ? (
                  <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin text-mist" />
                ) : (
                  <Plus className="h-3.5 w-3.5 shrink-0 text-mist" />
                )}
                <span className="min-w-0 flex-1 truncate text-xs">{p.name}</span>
                <span className="shrink-0 text-[10px] text-mist">{p.entries.length}</span>
              </button>
            </li>
          ))}
        </ul>
      )}
      <form onSubmit={(e) => void create(e)} className="flex gap-1.5">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="New playlist name"
          maxLength={80}
          className="min-w-0 flex-1 rounded-lg border border-white/5 bg-surface-2 px-2.5 py-1.5 text-xs outline-none ring-[var(--accent)] focus:ring-1"
        />
        <button
          type="submit"
          disabled={!name.trim() || busy !== null}
          className="flex shrink-0 items-center gap-1 rounded-lg bg-[var(--accent)] px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-50"
        >
          {busy === "new" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />} New
        </button>
      </form>
      {done && (
        <p className="flex items-center gap-1 text-[11px] text-emerald-300">
          <Check className="h-3 w-3" /> {done}
        </p>
      )}
      {error && <p className="text-[11px] text-red-300">{error}</p>}
    </div>
  );
}
