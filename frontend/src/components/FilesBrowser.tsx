import {
  ChevronRight,
  CircleArrowOutUpRight,
  Folder,
  FolderTree,
  HardDrive,
  ListPlus,
  Loader2,
  Music2,
  Plus,
  Play,
  Plug,
  RefreshCw,
  Repeat,
  Search,
  Server,
  Shuffle,
  Trash2,
  X,
} from "lucide-react";
import { Fragment, useCallback, useEffect, useRef, useState } from "react";
import { useCollapsed } from "../hooks/useCollapsed";
import { useSessionState } from "../hooks/useSessionState";
import { CollapseToggle } from "./CollapseToggle";
import { AddToPlaylist } from "./AddToPlaylist";
import { FilePlaylists } from "./FilePlaylists";
import { ModeButton } from "./LinkPlaylists";
import { api } from "../api/client";
import type {
  AddDrivePayload,
  BrowseResult,
  FilePlaylist,
  FileSearchResponse,
  FileSource,
  SavedState,
} from "../types";

interface Props {
  onPlay: () => void;
  /** What plays now (to light up the folder or playlist that is playing). */
  saved?: SavedState;
  playingPos?: number | null;
}

interface FolderModes {
  shuffle: boolean;
  loop: boolean;
  recursive: boolean;
}

const MODES_KEY = "safydo.files.folderModes";

/** Folder play modes are a preference: kept in this browser across sessions. */
function loadModes(): FolderModes {
  try {
    const raw = localStorage.getItem(MODES_KEY);
    if (raw) return { shuffle: false, loop: false, recursive: false, ...JSON.parse(raw) };
  } catch {
    /* storage blocked */
  }
  return { shuffle: false, loop: false, recursive: false };
}

const FOLDER = "\u0000folder"; // addFor value for "the whole folder" (no file path has a NUL)

const BLANK_DRIVE: AddDrivePayload = {
  type: "smb",
  host: "",
  share: "",
  label: "",
  username: "",
  password: "",
  domain: "",
};

function SourceIcon({ type }: { type: FileSource["type"] }) {
  if (type === "usb") return <HardDrive className="h-3.5 w-3.5" />;
  return <Server className="h-3.5 w-3.5" />;
}

export function FilesBrowser({ onPlay, saved, playingPos }: Props) {
  const [tab, setTab] = useSessionState<"browse" | "playlists">("files.view", "browse");
  const [playlists, setPlaylists] = useState<FilePlaylist[]>([]);
  const [modes, setModesState] = useState<FolderModes>(loadModes);
  const [addFor, setAddFor] = useState<string | null>(null); // a file path, or FOLDER
  const [startingFolder, setStartingFolder] = useState(false);
  const [query, setQuery] = useState("");
  const [found, setFound] = useState<FileSearchResponse | null>(null);
  const [searching, setSearching] = useState(false);
  const searchSeq = useRef(0);
  const [sources, setSources] = useState<FileSource[]>([]);
  const [collapsed, toggleCollapsed] = useCollapsed("files");
  const [active, setActive] = useState("usb");
  const [path, setPath] = useState("");
  const [view, setView] = useState<BrowseResult | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [busyDrive, setBusyDrive] = useState<string | null>(null);
  const [showAdd, setShowAdd] = useState(false);
  const [form, setForm] = useState<AddDrivePayload>(BLANK_DRIVE);
  const [adding, setAdding] = useState(false);
  const [addError, setAddError] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const activeSource = sources.find((s) => s.id === active);

  const loadSources = useCallback(async () => {
    try {
      const list = await api.filesSources();
      setSources(list);
      return list;
    } catch (e) {
      setError(e instanceof Error ? e.message : "Failed to load sources");
      return [];
    }
  }, []);

  // Only the newest listing lands: a slow folder must not replace the one
  // clicked after it (the breadcrumb would name one folder, the list another).
  const browseSeq = useRef(0);
  const browse = useCallback(async (source: string, at: string) => {
    const seq = ++browseSeq.current;
    setLoading(true);
    setError(null);
    try {
      const res = await api.filesBrowse(source, at);
      if (seq === browseSeq.current) setView(res);
    } catch (e) {
      if (seq !== browseSeq.current) return;
      setView(null);
      setError(e instanceof Error ? e.message : "Cannot open folder");
    } finally {
      if (seq === browseSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadSources();
  }, [loadSources]);

  const loadPlaylists = useCallback(async () => {
    try {
      setPlaylists((await api.filePlaylists()).playlists);
    } catch {
      /* the panel still browses without them */
    }
  }, []);
  useEffect(() => {
    void loadPlaylists();
  }, [loadPlaylists]);

  const folderPlaying =
    saved?.source === "usb_folder" &&
    saved.meta?.folder_source === active &&
    (saved.meta?.folder_path ?? "") === path;

  const setMode = (key: keyof FolderModes) => {
    const next = { ...modes, [key]: !modes[key] };
    setModesState(next);
    try {
      localStorage.setItem(MODES_KEY, JSON.stringify(next));
    } catch {
      /* storage blocked */
    }
    // The folder on screen is playing: shuffle and loop apply right away.
    if (folderPlaying && key !== "recursive") {
      api.folderModes({ [key]: next[key] }).catch((e) =>
        setError(e instanceof Error ? e.message : "Could not change the mode")
      );
    }
  };

  const playFolder = async () => {
    setStartingFolder(true);
    setError(null);
    try {
      await api.playFolder({ source: active, path, ...modes });
      onPlay();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Playback failed");
    } finally {
      setStartingFolder(false);
    }
  };

  const mounted = Boolean(activeSource?.mounted);
  useEffect(() => {
    if (mounted) void browse(active, path);
    else {
      browseSeq.current++; // a listing still in flight is for a source that went away
      setView(null);
    }
  }, [active, path, mounted, browse]);

  // Sources are re-read too: a USB stick plugged in after the page loaded
  // only shows up that way, and that is exactly when nothing is mounted.
  const refresh = async () => {
    const list = await loadSources();
    // Newly mounted: the effect lists it. Still mounted: nothing re-runs it.
    if (mounted && list.find((s) => s.id === active)?.mounted) await browse(active, path);
  };

  const openSource = (id: string) => {
    setActive(id);
    setPath("");
    setShowAdd(false);
  };

  useEffect(() => setAddFor(null), [active, path, query]);

  // A new folder or drive starts a new search.
  useEffect(() => {
    setQuery("");
    setFound(null);
  }, [active, path]);

  // Search this folder and everything below it, 150 ms after the last key.
  // Only the newest answer lands, as with browsing.
  useEffect(() => {
    const q = query.trim();
    const seq = ++searchSeq.current;
    if (!q) {
      setFound(null);
      setSearching(false);
      return;
    }
    setSearching(true);
    const t = setTimeout(async () => {
      try {
        const res = await api.filesSearch(active, path, q);
        if (seq === searchSeq.current) setFound(res);
      } catch (e) {
        if (seq === searchSeq.current) setError(e instanceof Error ? e.message : "Search failed");
      } finally {
        if (seq === searchSeq.current) setSearching(false);
      }
    }, 150);
    return () => clearTimeout(t);
  }, [query, active, path]);

  const searchActive = query.trim() !== "";

  const play = async (filePath: string) => {
    try {
      await api.playFile(filePath);
      onPlay();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Playback failed");
    }
  };

  const mount = async (id: string) => {
    setBusyDrive(id);
    setError(null);
    try {
      await api.filesMountDrive(id);
      // The listing follows from the effect once the source reads as mounted.
      setPath("");
      await loadSources();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Mount failed");
    } finally {
      setBusyDrive(null);
    }
  };

  const eject = async () => {
    setBusyDrive("usb");
    setError(null);
    setNotice(null);
    try {
      const r = await api.usbEject();
      if (active === "usb") setPath("");
      await loadSources();
      setNotice(`${r.stopped ? "Playback stopped. " : ""}You can unplug the stick now.`);
      if (r.stopped) onPlay();
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not remove the stick");
    } finally {
      setBusyDrive(null);
    }
  };

  const remove = async (id: string, label: string) => {
    if (!confirm(`Remove network drive "${label}"?`)) return;
    setBusyDrive(id);
    try {
      await api.filesRemoveDrive(id);
      const list = await loadSources();
      if (active === id) openSource(list[0]?.id ?? "usb");
    } catch (e) {
      setError(e instanceof Error ? e.message : "Remove failed");
    } finally {
      setBusyDrive(null);
    }
  };

  const submitDrive = async (e: React.FormEvent) => {
    e.preventDefault();
    setAdding(true);
    setAddError(null);
    try {
      const res = await api.filesAddDrive({
        ...form,
        host: form.host.trim(),
        share: form.share.trim(),
      });
      await loadSources();
      setShowAdd(false);
      setForm(BLANK_DRIVE);
      openSource(res.id);
    } catch (e) {
      setAddError(e instanceof Error ? e.message : "Could not add drive");
    } finally {
      setAdding(false);
    }
  };

  const crumbs = path ? path.split("/") : [];

  return (
    <section className="glass rounded-2xl p-4" data-collapsed={collapsed}>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex min-w-0 items-center gap-1.5 font-display text-lg font-semibold sm:gap-2">
          <Folder className="h-4 w-4 shrink-0 text-[var(--accent)]" /> Files
          {tab === "browse" && activeSource && (
            <span className="hidden min-w-0 max-w-[12rem] truncate text-sm font-normal sm:inline text-mist">({activeSource.label})</span>
          )}
        </h2>
        <div className="flex items-center gap-1">
          {!collapsed && (
            <div className="flex gap-0.5 rounded-full bg-black/20 p-0.5">
              {(
                [
                  ["browse", "Browse"],
                  ["playlists", `Playlists${playlists.length ? ` (${playlists.length})` : ""}`],
                ] as const
              ).map(([id, label]) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => {
                    setTab(id);
                    if (id === "playlists") void loadPlaylists();
                  }}
                  className={`rounded-full px-2.5 py-1 text-xs font-medium transition-colors sm:px-3 ${
                    tab === id ? "bg-[var(--accent)] text-white" : "text-mist hover:text-white"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          )}
          <button
            type="button"
            onClick={() => void (tab === "playlists" ? loadPlaylists() : refresh())}
            disabled={loading}
            className="rounded-lg p-2 text-mist hover:bg-white/5 hover:text-white disabled:opacity-40"
            aria-label="Refresh"
          >
            <RefreshCw className={`h-4 w-4 ${loading ? "animate-spin" : ""}`} />
          </button>
          <CollapseToggle collapsed={collapsed} onToggle={toggleCollapsed} label="Files" />
        </div>
      </div>

      {tab === "playlists" ? (
        <>
          {error && <p className="mb-2 text-xs text-red-300">{error}</p>}
          <FilePlaylists
            playlists={playlists}
            reload={() => void loadPlaylists()}
            onPlay={onPlay}
            onError={setError}
            playingId={saved?.source === "file_playlist" ? saved.meta?.playlist_id : undefined}
            playingPos={playingPos}
          />
        </>
      ) : (
      <>
      {/* Source chips */}
      <div className="mb-3 flex flex-wrap gap-1 sm:gap-2">
        {sources.map((s) => (
          <Fragment key={s.id}>
          <div className="group relative">
            <button
              type="button"
              onClick={() => openSource(s.id)}
              className={`flex items-center gap-1.5 rounded-lg px-2 py-1.5 text-xs sm:px-2.5 transition-colors ${
                active === s.id
                  ? "bg-[var(--accent)] text-white"
                  : "bg-white/5 text-mist hover:bg-white/10"
              } ${s.type !== "usb" ? "pr-6 sm:pr-6" : ""}`}
            >
              <SourceIcon type={s.type} />
              <span className="max-w-[9rem] truncate">{s.label}</span>
              {!s.mounted && (
                <span className="ml-0.5 h-1.5 w-1.5 rounded-full bg-amber-400" title="Not mounted" />
              )}
            </button>
            {s.type !== "usb" && (
              <button
                type="button"
                onClick={() => void remove(s.id, s.label)}
                disabled={busyDrive === s.id}
                className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-0.5 text-white/70 opacity-0 transition-opacity hover:text-red-300 group-hover:opacity-100"
                aria-label={`Remove ${s.label}`}
              >
                <Trash2 className="h-3 w-3" />
              </button>
            )}
          </div>
          {s.type === "usb" && s.mounted && (
            <button
              type="button"
              onClick={() => void eject()}
              disabled={busyDrive === "usb"}
              className="flex items-center gap-1 rounded-lg bg-white/5 px-2 py-1.5 text-xs text-mist sm:px-2.5 hover:bg-white/10 hover:text-white disabled:opacity-50"
            >
              {busyDrive === "usb" ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <CircleArrowOutUpRight className="h-3.5 w-3.5" />
              )}
              Safely remove
            </button>
          )}
          </Fragment>
        ))}
        <button
          type="button"
          onClick={() => {
            setShowAdd((v) => !v);
            setAddError(null);
          }}
          className="flex items-center gap-1 rounded-lg bg-white/5 px-2 py-1.5 text-xs text-mist sm:px-2.5 hover:bg-white/10 hover:text-white"
        >
          <Plus className="h-3.5 w-3.5" />
          Network drive
        </button>
      </div>

      {notice && !sources.some((s) => s.type === "usb" && s.mounted) && <p className="mb-2 text-xs text-emerald-300">{notice}</p>}

      {/* Add-drive form */}
      {showAdd && (
        <form
          onSubmit={submitDrive}
          className="mb-3 space-y-2 rounded-xl border border-white/10 bg-black/20 p-3"
        >
          <div className="flex items-center justify-between">
            <span className="text-xs font-semibold">Add network drive</span>
            <button type="button" onClick={() => setShowAdd(false)} className="text-mist hover:text-white">
              <X className="h-4 w-4" />
            </button>
          </div>
          <div className="flex gap-2">
            {(["smb", "nfs"] as const).map((t) => (
              <button
                key={t}
                type="button"
                onClick={() => setForm((f) => ({ ...f, type: t }))}
                className={`flex-1 rounded-lg py-1.5 text-xs uppercase transition-colors ${
                  form.type === t ? "bg-[var(--accent)] text-white" : "bg-white/5 text-mist hover:bg-white/10"
                }`}
              >
                {t === "smb" ? "SMB / Windows" : "NFS"}
              </button>
            ))}
          </div>
          <div className="grid grid-cols-1 gap-2 sm:grid-cols-2">
            <input
              required
              value={form.host}
              onChange={(e) => setForm((f) => ({ ...f, host: e.target.value }))}
              placeholder="Server (nas.local or IP)"
              className="rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-xs outline-none focus:border-[var(--accent)]"
            />
            <input
              required
              value={form.share}
              onChange={(e) => setForm((f) => ({ ...f, share: e.target.value }))}
              placeholder={form.type === "smb" ? "Share (music)" : "Export (/volume1/music)"}
              className="rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-xs outline-none focus:border-[var(--accent)]"
            />
            <input
              value={form.label}
              onChange={(e) => setForm((f) => ({ ...f, label: e.target.value }))}
              placeholder="Name (optional)"
              className="rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-xs outline-none focus:border-[var(--accent)] sm:col-span-2"
            />
            {form.type === "smb" && (
              <>
                <input
                  value={form.username}
                  onChange={(e) => setForm((f) => ({ ...f, username: e.target.value }))}
                  placeholder="Username (blank = guest)"
                  autoComplete="off"
                  className="rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-xs outline-none focus:border-[var(--accent)]"
                />
                <input
                  type="password"
                  value={form.password}
                  onChange={(e) => setForm((f) => ({ ...f, password: e.target.value }))}
                  placeholder="Password"
                  autoComplete="new-password"
                  className="rounded-lg border border-white/10 bg-white/5 px-3 py-2 text-xs outline-none focus:border-[var(--accent)]"
                />
              </>
            )}
          </div>
          {addError && <p className="text-xs text-red-300">{addError}</p>}
          <button
            type="submit"
            disabled={adding}
            className="flex w-full items-center justify-center gap-2 rounded-lg bg-[var(--accent)] py-2 text-xs font-medium text-white disabled:opacity-50"
          >
            {adding ? <Loader2 className="h-4 w-4 animate-spin" /> : <Plus className="h-4 w-4" />}
            {adding ? "Mounting…" : "Add & mount"}
          </button>
          <p className="text-[10px] text-mist">
            Mounted read-only. SMB password is stored only on the Pi, never shown again.
          </p>
        </form>
      )}

      {/* Breadcrumb, inside a folder only: the title names the drive */}
      {activeSource?.mounted && path && (
        <div className="mb-2 flex flex-wrap items-center gap-1 text-xs text-mist">
          <button
            type="button"
            onClick={() => setPath("")}
            className="rounded px-1.5 py-0.5 hover:text-white"
            title={activeSource.label}
            aria-label={`Back to the top of ${activeSource.label}`}
          >
            <SourceIcon type={activeSource.type} />
          </button>
          {crumbs.map((c, i) => {
            const to = crumbs.slice(0, i + 1).join("/");
            return (
              <span key={to} className="flex items-center gap-1">
                <ChevronRight className="h-3 w-3 opacity-50" />
                <button
                  type="button"
                  onClick={() => setPath(to)}
                  className={`rounded px-1.5 py-0.5 hover:text-white ${i === crumbs.length - 1 ? "text-white" : ""}`}
                >
                  {c}
                </button>
              </span>
            );
          })}
        </div>
      )}

      {error && <p className="mb-2 text-xs text-red-300">{error}</p>}

      {/* Folder bar: play the whole folder, its modes, add it to a playlist */}
      {activeSource?.mounted && view && (view.files.length > 0 || view.dirs.length > 0) && (
        <div className="mb-2 flex flex-wrap items-center gap-1 rounded-xl bg-black/20 p-1">
          <button
            type="button"
            onClick={() => void playFolder()}
            disabled={startingFolder || (view.files.length === 0 && !modes.recursive)}
            title={
              view.files.length === 0 && !modes.recursive
                ? "No audio files here: switch on subfolders to play everything below"
                : "Play every file in this folder"
            }
            className="flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-2.5 py-1.5 text-xs font-medium text-white disabled:opacity-40"
          >
            {startingFolder ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Play className="h-3.5 w-3.5" />}
            Play folder
          </button>
          <ModeButton on={modes.shuffle} onClick={() => setMode("shuffle")} label="Random order">
            <Shuffle className="h-4 w-4" />
          </ModeButton>
          <ModeButton on={modes.loop} onClick={() => setMode("loop")} label="Loop the folder">
            <Repeat className="h-4 w-4" />
          </ModeButton>
          <ModeButton on={modes.recursive} onClick={() => setMode("recursive")} label="Include subfolders">
            <FolderTree className="h-4 w-4" />
          </ModeButton>
          <div className="relative min-w-[9rem] flex-1">
            {searching ? (
              <Loader2 className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 animate-spin text-mist" />
            ) : (
              <Search className="pointer-events-none absolute left-2.5 top-1/2 h-3.5 w-3.5 -translate-y-1/2 text-mist" />
            )}
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Escape") setQuery("");
              }}
              placeholder="Search here and below"
              aria-label="Search file names in this folder and its subfolders"
              maxLength={200}
              className="w-full rounded-lg border border-white/5 bg-surface-2 py-1.5 pl-8 pr-7 text-xs outline-none ring-[var(--accent)] focus:ring-1 [&::-webkit-search-cancel-button]:hidden"
            />
            {query && (
              <button
                type="button"
                onClick={() => setQuery("")}
                aria-label="Clear search"
                className="absolute right-1 top-1/2 -translate-y-1/2 rounded p-1 text-mist hover:text-white"
              >
                <X className="h-3.5 w-3.5" />
              </button>
            )}
          </div>
          {folderPlaying && (
            <span className="px-1 text-[11px] text-[var(--accent)]">
              playing{playingPos != null && saved?.meta?.count ? ` ${playingPos + 1}/${saved.meta.count}` : ""}
            </span>
          )}
          {view.files.length > 0 && (
            <button
              type="button"
              onClick={() => setAddFor(addFor === FOLDER ? null : FOLDER)}
              title="Add this folder's files to a playlist"
              aria-label="Add this folder's files to a playlist"
              className="ml-auto rounded-lg p-2 text-mist hover:bg-white/5 hover:text-white"
            >
              <ListPlus className="h-4 w-4" />
            </button>
          )}
        </div>
      )}
      {addFor === FOLDER && view && (
        <AddToPlaylist
          paths={view.files.map((f) => f.path)}
          label={`this folder's ${view.files.length === 1 ? "file" : `${view.files.length} files`}`}
          playlists={playlists}
          onClose={() => setAddFor(null)}
          onChanged={() => void loadPlaylists()}
        />
      )}

      {/* Body */}
      {!activeSource ? (
        <p className="py-6 text-center text-xs text-mist">No sources</p>
      ) : !activeSource.mounted ? (
        <div className="flex flex-col items-center gap-3 py-6">
          <p className="text-center text-xs text-mist">
            {activeSource.type === "usb" ? "No USB drive mounted" : `${activeSource.label} is not mounted`}
          </p>
          {activeSource.type !== "usb" && (
            <button
              type="button"
              onClick={() => void mount(activeSource.id)}
              disabled={busyDrive === activeSource.id}
              className="flex items-center gap-2 rounded-lg bg-white/5 px-3 py-1.5 text-xs text-mist hover:bg-white/10 hover:text-white disabled:opacity-50"
            >
              {busyDrive === activeSource.id ? (
                <Loader2 className="h-3.5 w-3.5 animate-spin" />
              ) : (
                <Plug className="h-3.5 w-3.5" />
              )}
              Mount
            </button>
          )}
        </div>
      ) : searchActive ? (
        <div>
          <p className="mb-1 px-2 text-[11px] text-mist">
            {found
              ? found.total === 0
                ? "No file names match"
                : found.truncated
                  ? `First ${found.results.length} of ${found.total} matches`
                  : `${found.total} ${found.total === 1 ? "match" : "matches"}`
              : "Searching…"}
            {found?.partial_index && " · this drive is too large to search completely, so some files are left out"}
          </p>
          <ul className="max-h-72 space-y-1 overflow-y-auto">
            {found?.results.map((f) => (
              <li key={f.path}>
                <div className="group flex items-center rounded-lg hover:bg-white/5">
                  <button
                    type="button"
                    onClick={() => void play(f.path)}
                    className="flex min-w-0 flex-1 items-center gap-2 px-2 py-1.5 text-left"
                  >
                    <Music2 className="h-4 w-4 shrink-0 text-mist" />
                    <span className="min-w-0 flex-1">
                      <span className="block truncate text-xs">{f.name}</span>
                      {f.folder && (
                        <span className="flex items-center gap-1 truncate text-[10px] text-mist">
                          <Folder className="h-2.5 w-2.5 shrink-0" />
                          {f.folder}
                        </span>
                      )}
                    </span>
                    <Play className="h-3.5 w-3.5 shrink-0 text-mist opacity-0 group-hover:opacity-100" />
                  </button>
                  <button
                    type="button"
                    onClick={() => setAddFor(addFor === f.path ? null : f.path)}
                    aria-label={`Add ${f.name} to a playlist`}
                    title="Add to a playlist"
                    className={`shrink-0 rounded-lg p-2 hover:text-white ${
                      addFor === f.path ? "text-[var(--accent)]" : "text-mist"
                    }`}
                  >
                    <ListPlus className="h-3.5 w-3.5" />
                  </button>
                </div>
                {addFor === f.path && (
                  <AddToPlaylist
                    paths={[f.path]}
                    label={f.name}
                    playlists={playlists}
                    onClose={() => setAddFor(null)}
                    onChanged={() => void loadPlaylists()}
                  />
                )}
              </li>
            ))}
          </ul>
        </div>
      ) : loading && !view ? (
        <p className="py-6 text-center text-xs text-mist">Loading…</p>
      ) : (
        <ul className="max-h-72 space-y-1 overflow-y-auto">
          {view?.dirs.map((d) => (
            <li key={d.rel}>
              <button
                type="button"
                onClick={() => setPath(d.rel)}
                className="flex w-full items-center gap-2 rounded-lg px-2 py-2 text-left hover:bg-white/5"
              >
                <Folder className="h-4 w-4 shrink-0 text-[var(--accent)]" />
                <span className="truncate text-xs">{d.name}</span>
                <ChevronRight className="ml-auto h-3.5 w-3.5 shrink-0 text-mist" />
              </button>
            </li>
          ))}
          {view?.files.map((f) => (
            <li key={f.path}>
              <div className="group flex items-center rounded-lg hover:bg-white/5">
                <button
                  type="button"
                  onClick={() => void play(f.path)}
                  className="flex min-w-0 flex-1 items-center gap-2 px-2 py-2 text-left"
                >
                  <Music2 className="h-4 w-4 shrink-0 text-mist" />
                  <span className="truncate text-xs">{f.name}</span>
                  <Play className="ml-auto h-3.5 w-3.5 shrink-0 text-mist opacity-0 group-hover:opacity-100" />
                </button>
                <button
                  type="button"
                  onClick={() => setAddFor(addFor === f.path ? null : f.path)}
                  aria-label={`Add ${f.name} to a playlist`}
                  title="Add to a playlist"
                  className={`shrink-0 rounded-lg p-2 hover:text-white ${
                    addFor === f.path ? "text-[var(--accent)]" : "text-mist"
                  }`}
                >
                  <ListPlus className="h-3.5 w-3.5" />
                </button>
              </div>
              {addFor === f.path && (
                <AddToPlaylist
                  paths={[f.path]}
                  label={f.name}
                  playlists={playlists}
                  onClose={() => setAddFor(null)}
                  onChanged={() => void loadPlaylists()}
                />
              )}
            </li>
          ))}
          {view && view.dirs.length === 0 && view.files.length === 0 && (
            <li className="py-6 text-center text-xs text-mist">Empty folder</li>
          )}
        </ul>
      )}
      </>
      )}
    </section>
  );
}
