import { Loader2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { Stream } from "../types";

interface Props {
  stream: Stream;
  busy: boolean;
  onPick: (url: string) => void;
}

/** The pictures on a station's website, to tap the one that is its logo. */
export function LogoPicker({ stream, busy, onPick }: Props) {
  const [found, setFound] = useState<Awaited<ReturnType<typeof api.logoOptions>> | null>(null);
  const [error, setError] = useState<string | null>(null);
  // Too small, a banner, or it doesn't load.
  const [skip, setSkip] = useState<Set<string>>(new Set());
  const latest = useRef(0);

  const load = useCallback(async () => {
    const run = ++latest.current;
    setFound(null);
    setError(null);
    setSkip(new Set());
    try {
      const got = await api.logoOptions(stream.id, { url: stream.url, name: stream.name, homepage: stream.homepage });
      if (run === latest.current) setFound(got);
    } catch (e) {
      if (run === latest.current) setError(e instanceof Error ? e.message : "The website could not be read");
    }
  }, [stream.id, stream.url, stream.name, stream.homepage]);

  // Typing in the Website field above looks there once it rests.
  useEffect(() => {
    const t = window.setTimeout(() => void load(), 700);
    return () => {
      window.clearTimeout(t);
      latest.current++;
    };
  }, [load]);

  const drop = (url: string) => setSkip((s) => new Set(s).add(url));
  const images = found?.images.filter((i) => !skip.has(i.url)) ?? [];
  if (error) return <p role="alert" className="mt-2 text-xs text-red-300">{error}</p>;
  if (!found)
    return (
      <p role="status" className="mt-2 flex items-center gap-2 text-xs text-mist">
        <Loader2 className="h-3.5 w-3.5 animate-spin" /> Looking at the station's website
      </p>
    );
  return (
    <div className="mt-2 rounded-lg bg-black/20 p-2">
      <p className="mb-2 break-words text-xs text-mist">
        {!found.website
          ? "No website is known for this station. Type it in the Website field above."
          : images.length
            ? `From ${found.website}. Tap the right one.`
            : `Nothing usable on ${found.website}. Try another page of the site in the Website field above.`}
      </p>
      <div className="grid max-h-72 grid-cols-[repeat(auto-fill,minmax(5.5rem,1fr))] gap-2 overflow-y-auto">
        {images.map((i) => (
          <button
            key={i.url}
            type="button"
            disabled={busy}
            onClick={() => onPick(i.url)}
            title={i.label}
            className="min-w-0 rounded-lg p-1 text-left hover:bg-white/10 disabled:opacity-50"
          >
            <span className="flex aspect-square items-center justify-center overflow-hidden rounded-md bg-neutral-400">
              <img
                src={i.url}
                alt={i.label}
                referrerPolicy="no-referrer"
                decoding="async"
                onError={() => drop(i.url)}
                onLoad={(e) => {
                  const { naturalWidth: w, naturalHeight: h } = e.currentTarget;
                  if (w && h && (Math.min(w, h) < 16 || Math.max(w, h) > 4 * Math.min(w, h))) drop(i.url);
                }}
                className="h-full w-full object-contain"
              />
            </span>
            <span className="mt-1 block truncate text-[10px] text-mist">{i.label}</span>
          </button>
        ))}
      </div>
    </div>
  );
}
