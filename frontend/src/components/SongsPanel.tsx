import { ExternalLink, Heart, History } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import { useCollapsed } from "../hooks/useCollapsed";
import { useSessionState } from "../hooks/useSessionState";
import type { Song, SongsStatus } from "../types";
import { CollapseToggle } from "./CollapseToggle";
import { DeleteButton } from "./DeleteButton";

const PAGE = 30;

const search = (title: string) => `https://www.youtube.com/results?search_query=${encodeURIComponent(title)}`;

function when(at: number): string {
  const d = new Date(at * 1000);
  const time = d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
  if (d.toDateString() === new Date().toDateString()) return time;
  return `${d.toLocaleDateString([], { day: "numeric", month: "short" })}, ${time}`;
}

export function LikeButton({
  song,
  liked,
  onDone,
  big,
}: {
  song: { title: string; station: string };
  liked: boolean;
  onDone?: () => void;
  big?: boolean;
}) {
  const [busy, setBusy] = useState(false);
  const [failed, setFailed] = useState<string | null>(null);
  const label = failed ?? (liked ? "Take off the liked songs" : "Like this song");
  return (
    <button
      type="button"
      disabled={busy}
      aria-pressed={liked}
      aria-label={`${label}: ${song.title}`}
      title={label}
      onClick={async () => {
        setBusy(true);
        setFailed(null);
        try {
          await api.likeSong(song.title, song.station, !liked);
        } catch (e) {
          setFailed(e instanceof Error ? e.message : "That didn't work");
        } finally {
          setBusy(false);
          onDone?.();
        }
      }}
      className={`flex shrink-0 items-center justify-center rounded-full transition-colors disabled:opacity-50 ${
        big ? "h-9 w-9 bg-white/5 hover:bg-white/10" : "p-2 hover:bg-white/5"
      } ${failed ? "text-red-300" : liked ? "text-[var(--accent)]" : "text-mist hover:text-white"}`}
    >
      <Heart className={big ? "h-5 w-5" : "h-4 w-4"} fill={liked ? "currentColor" : "none"} />
    </button>
  );
}

/** What the radio played, and the songs the user liked. */
export function SongsPanel({ status, onChange }: { status: SongsStatus; onChange: () => void }) {
  const [collapsed, toggleCollapsed] = useCollapsed("songs");
  const [tab, setTab] = useSessionState<"recent" | "liked">("songs.tab", "recent");
  const [lists, setLists] = useState<{ recent: Song[]; liked: Song[] }>({ recent: [], liked: [] });
  const [shown, setShown] = useState(PAGE);
  const [armed, setArmed] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (collapsed) return;
    let gone = false;
    api
      .songs()
      .then((got) => {
        if (gone) return;
        setLists(got);
        setError(null);
      })
      .catch((e) => !gone && setError(e instanceof Error ? e.message : "Could not load the songs"));
    return () => {
      gone = true;
    };
  }, [status.changed, collapsed]);

  useEffect(() => {
    if (!armed) return;
    const t = setTimeout(() => setArmed(false), 4000);
    return () => clearTimeout(t);
  }, [armed]);

  const songs = lists[tab];
  const clear = async () => {
    if (!armed) return setArmed(true);
    setArmed(false);
    try {
      await api.clearSongs();
      onChange();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    }
  };

  return (
    <section className="glass rounded-2xl p-4" data-collapsed={collapsed}>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-display text-sm font-semibold">
          <History className="h-4 w-4 text-[var(--accent)]" /> Songs
        </h2>
        <CollapseToggle collapsed={collapsed} onToggle={toggleCollapsed} label="Songs" />
      </div>
      <div>
        <div className="mb-2 flex items-center gap-1">
          {(["recent", "liked"] as const).map((id) => (
            <button
              key={id}
              type="button"
              aria-pressed={tab === id}
              onClick={() => {
                setTab(id);
                setShown(PAGE);
              }}
              className={`rounded-lg px-3 py-1.5 text-xs font-medium transition-colors ${
                tab === id ? "bg-white/10 text-white" : "text-mist hover:text-white"
              }`}
            >
              {id === "recent" ? "Played" : `Liked${lists.liked.length ? ` (${lists.liked.length})` : ""}`}
            </button>
          ))}
          {tab === "recent" && songs.length > 0 && (
            <span className="ml-auto">
              <DeleteButton armed={armed} onClick={() => void clear()} what="list of played songs" />
            </span>
          )}
        </div>
        {error && <p className="mb-2 text-xs text-red-300">{error}</p>}
        {songs.length === 0 ? (
          <p className="py-4 text-center text-sm text-mist">
            {tab === "recent"
              ? "Songs appear here while a radio station plays, if it sends their names."
              : "Tap the heart next to a song to keep it here."}
          </p>
        ) : (
          <ul className="max-h-[min(50vh,420px)] space-y-1 overflow-y-auto pr-1">
            {songs.slice(0, shown).map((s) => (
              <li key={`${s.at}${s.title}`} className="flex items-center gap-1 rounded-xl py-1 pl-2 hover:bg-white/5">
                <span className="min-w-0 flex-1">
                  <span className="block break-words text-sm">{s.title}</span>
                  <span className="block truncate text-[11px] tabular-nums text-mist">
                    {when(s.at)}
                    {s.station && ` · ${s.station}`}
                  </span>
                </span>
                <a
                  href={search(s.title)}
                  target="_blank"
                  rel="noreferrer noopener"
                  title="Look it up on YouTube"
                  aria-label={`Look up ${s.title} on YouTube`}
                  className="rounded-full p-2 text-mist transition-colors hover:bg-white/5 hover:text-white"
                >
                  <ExternalLink className="h-4 w-4" />
                </a>
                <LikeButton song={s} liked={tab === "liked" || Boolean(s.liked)} onDone={onChange} />
              </li>
            ))}
            {songs.length > shown && (
              <li>
                <button
                  type="button"
                  onClick={() => setShown(shown + PAGE * 2)}
                  className="w-full rounded-xl py-2 text-xs text-mist transition-colors hover:bg-white/5 hover:text-white"
                >
                  Show more ({songs.length - shown})
                </button>
              </li>
            )}
          </ul>
        )}
      </div>
    </section>
  );
}
