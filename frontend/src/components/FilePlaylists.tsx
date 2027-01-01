import { ArrowDown, ArrowUp, ChevronDown, ChevronRight, ListPlus, Loader2, Music2, Play, Plus, Repeat, Shuffle, X } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { useSessionState } from "../hooks/useSessionState";
import type { FilePlaylist } from "../types";
import { DeleteButton } from "./DeleteButton";
import { ModeButton } from "./LinkPlaylists";

interface Props {
  playlists: FilePlaylist[];
  reload: () => void;
  onPlay: () => void;
  onError: (msg: string | null) => void;
  /** File playlist playing now and the index (in mpv's queue) of its current entry. */
  playingId?: string;
  playingPos?: number | null;
}

type Patch = { name?: string; paths?: string[]; shuffle?: boolean; loop?: boolean };

export function FilePlaylists({ playlists: incoming, reload, onPlay, onError, playingId, playingPos }: Props) {
  const [name, setName] = useState("");
  const [openId, setOpenId] = useSessionState<string | null>("files.playlist.open", null);
  const [startingId, setStartingId] = useState<string | null>(null);
  const [confirmDelete, setConfirmDelete] = useState<string | null>(null);
  const [renaming, setRenaming] = useState<{ id: string; name: string } | null>(null);
  // Optimistic copy so reorders feel instant; reconciled on every reload.
  const [playlists, setPlaylists] = useState(incoming);
  useEffect(() => setPlaylists(incoming), [incoming]);

  useEffect(() => {
    if (!confirmDelete) return;
    const t = setTimeout(() => setConfirmDelete(null), 4000);
    return () => clearTimeout(t);
  }, [confirmDelete]);

  const update = async (p: FilePlaylist, patch: Patch) => {
    setPlaylists((ps) =>
      ps.map((x) => {
        if (x.id !== p.id) return x;
        const byPath = new Map(x.entries.map((e) => [e.path, e]));
        const entries = patch.paths ? patch.paths.map((path) => byPath.get(path)!).filter(Boolean) : x.entries;
        return { ...x, ...patch, entries };
      })
    );
    onError(null);
    try {
      await api.updateFilePlaylist(p.id, patch);
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not save playlist");
    }
    reload();
  };

  const create = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!name.trim()) return;
    onError(null);
    try {
      const p = await api.createFilePlaylist(name.trim());
      setName("");
      setOpenId(p.id);
      reload();
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not create playlist");
    }
  };

  const play = async (p: FilePlaylist, start?: number) => {
    setStartingId(p.id);
    onError(null);
    try {
      await api.playFilePlaylist(p.id, start);
      onPlay();
    } catch (err) {
      onError(err instanceof Error ? err.message : "Playback failed");
    } finally {
      setStartingId(null);
    }
  };

  const remove = async (p: FilePlaylist) => {
    if (confirmDelete !== p.id) {
      setConfirmDelete(p.id);
      return;
    }
    setConfirmDelete(null);
    try {
      await api.deleteFilePlaylist(p.id);
      reload();
    } catch (err) {
      onError(err instanceof Error ? err.message : "Could not delete playlist");
    }
  };

  const move = (p: FilePlaylist, from: number, to: number) => {
    if (to < 0 || to >= p.entries.length) return;
    const paths = p.entries.map((e) => e.path);
    const [x] = paths.splice(from, 1);
    paths.splice(to, 0, x);
    void update(p, { paths });
  };

  return (
    <div>
      <form onSubmit={(e) => void create(e)} className="mb-3 flex gap-2">
        <input
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="New playlist name"
          maxLength={80}
          className="min-w-0 flex-1 rounded-xl border border-white/5 bg-surface-2 px-3 py-2 text-xs outline-none ring-[var(--accent)] focus:ring-1"
        />
        <button
          type="submit"
          disabled={!name.trim()}
          className="flex shrink-0 items-center gap-1.5 rounded-xl bg-[var(--accent)] px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
        >
          <Plus className="h-4 w-4" /> Create
        </button>
      </form>

      {playlists.length === 0 ? (
        <p className="py-6 text-center text-xs text-mist">
          No playlists yet. In Browse, use <ListPlus className="inline h-3 w-3" /> on a file or a folder to start one.
        </p>
      ) : (
        <ul className="max-h-[min(60vh,560px)] space-y-1 overflow-y-auto pr-1">
          {playlists.map((p) => {
            const open = openId === p.id;
            const playing = playingId === p.id;
            const missing = p.entries.filter((e) => !e.available).length;
            const chevron = open ? (
              <ChevronDown className="h-4 w-4 shrink-0 text-mist" />
            ) : (
              <ChevronRight className="h-4 w-4 shrink-0 text-mist" />
            );
            const meta = (
              <span className="block text-[11px] text-mist">
                {p.entries.length} {p.entries.length === 1 ? "file" : "files"}
                {missing > 0 && ` · ${missing} not available`}
                {playing && playingPos != null && ` · playing ${playingPos + 1}/${p.entries.length - missing}`}
              </span>
            );
            return (
              <li key={p.id} className={`rounded-xl ${playing ? "bg-white/[0.07]" : ""}`}>
                <div className="flex items-center gap-1 pr-1">
                  {renaming?.id === p.id ? (
                    <div className="flex min-w-0 flex-1 items-center gap-2 px-2 py-2">
                      {chevron}
                      <span className="min-w-0 flex-1">
                        <input
                          autoFocus
                          value={renaming.name}
                          maxLength={80}
                          aria-label="Playlist name"
                          onChange={(e) => setRenaming({ id: p.id, name: e.target.value })}
                          onKeyDown={(e) => {
                            if (e.key === "Enter") e.currentTarget.blur();
                            if (e.key === "Escape") {
                              e.currentTarget.dataset.cancel = "1";
                              e.currentTarget.blur();
                            }
                          }}
                          onBlur={(e) => {
                            const cancelled = e.currentTarget.dataset.cancel === "1";
                            const next = renaming.name.trim();
                            setRenaming(null);
                            if (!cancelled && next && next !== p.name) void update(p, { name: next });
                          }}
                          className="w-full rounded bg-surface-2 px-1.5 py-0.5 text-sm font-medium outline-none ring-1 ring-[var(--accent)]"
                        />
                        {meta}
                      </span>
                    </div>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setOpenId(open ? null : p.id)}
                      aria-expanded={open}
                      className="flex min-w-0 flex-1 items-center gap-2 px-2 py-2 text-left"
                    >
                      {chevron}
                      <span className="min-w-0 flex-1">
                        <span
                          className="block truncate text-sm font-medium"
                          style={playing ? { color: "var(--accent)" } : undefined}
                          onDoubleClick={(e) => {
                            e.stopPropagation();
                            setRenaming({ id: p.id, name: p.name });
                          }}
                          title="Double-click to rename"
                        >
                          {p.name}
                        </span>
                        {meta}
                      </span>
                    </button>
                  )}
                  <ModeButton on={p.shuffle} onClick={() => void update(p, { shuffle: !p.shuffle })} label="Random order">
                    <Shuffle className="h-4 w-4" />
                  </ModeButton>
                  <ModeButton on={p.loop} onClick={() => void update(p, { loop: !p.loop })} label="Loop playlist">
                    <Repeat className="h-4 w-4" />
                  </ModeButton>
                  <button
                    type="button"
                    onClick={() => void play(p)}
                    disabled={startingId !== null || p.entries.length === missing}
                    aria-label={`Play ${p.name}`}
                    className="rounded-lg p-2 text-mist hover:bg-white/5 hover:text-white disabled:opacity-40"
                  >
                    {startingId === p.id ? <Loader2 className="h-4 w-4 animate-spin" /> : <Play className="h-4 w-4" />}
                  </button>
                  <DeleteButton armed={confirmDelete === p.id} onClick={() => void remove(p)} what="playlist" />
                </div>
                {open && (
                  <div className="mt-1 rounded-xl bg-black/20 p-2">
                    {p.entries.length === 0 ? (
                      <p className="py-3 text-center text-xs text-mist">
                        Empty — add files with <ListPlus className="inline h-3 w-3" /> in Browse.
                      </p>
                    ) : (
                      <ol className="space-y-0.5">
                        {p.entries.map((e, i) => {
                          // mpv's queue leaves unavailable files out, so its index
                          // only matches ours when every file is there.
                          const current = playing && !p.shuffle && missing === 0 && playingPos === i;
                          return (
                            <li
                              key={e.path}
                              className={`flex items-center gap-1 rounded-lg pr-0.5 ${current ? "bg-white/[0.07]" : "hover:bg-white/5"}`}
                            >
                              <button
                                type="button"
                                onClick={() => void play(p, i)}
                                disabled={!e.available}
                                className="flex min-w-0 flex-1 items-center gap-2 px-1.5 py-1.5 text-left disabled:opacity-40"
                                title={e.available ? "Play from here" : "Not available: is the drive plugged in?"}
                              >
                                <span className="w-6 shrink-0 text-right text-[11px] tabular-nums text-mist">{i + 1}</span>
                                <Music2 className="h-3.5 w-3.5 shrink-0 text-mist" />
                                <span className="min-w-0 flex-1">
                                  <span
                                    className="block truncate text-xs"
                                    style={current ? { color: "var(--accent)" } : undefined}
                                  >
                                    {e.name}
                                  </span>
                                  <span className="block truncate text-[10px] text-mist">{e.folder}</span>
                                </span>
                              </button>
                              <button
                                type="button"
                                onClick={() => move(p, i, i - 1)}
                                disabled={i === 0}
                                aria-label="Move up"
                                className="rounded p-1.5 text-mist hover:bg-white/5 hover:text-white disabled:opacity-25"
                              >
                                <ArrowUp className="h-3.5 w-3.5" />
                              </button>
                              <button
                                type="button"
                                onClick={() => move(p, i, i + 1)}
                                disabled={i === p.entries.length - 1}
                                aria-label="Move down"
                                className="rounded p-1.5 text-mist hover:bg-white/5 hover:text-white disabled:opacity-25"
                              >
                                <ArrowDown className="h-3.5 w-3.5" />
                              </button>
                              <button
                                type="button"
                                onClick={() => void update(p, { paths: p.entries.filter((x) => x.path !== e.path).map((x) => x.path) })}
                                aria-label="Remove from playlist"
                                title="Remove from playlist (the file stays on the drive)"
                                className="rounded p-1.5 text-mist hover:bg-white/5 hover:text-red-300"
                              >
                                <X className="h-3.5 w-3.5" />
                              </button>
                            </li>
                          );
                        })}
                      </ol>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}
