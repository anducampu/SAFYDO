import { Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { LoudnessState, LoudnessTarget } from "../types";
import { Switch } from "./CodecZero";

const LEVELS: { id: LoudnessTarget; label: string }[] = [
  { id: "loud", label: "Louder" },
  { id: "balanced", label: "Balanced" },
  { id: "even", label: "Most even" },
];

const db = (n: number) => `${n > 0 ? "+" : n < 0 ? "−" : ""}${Math.abs(n).toFixed(1)} dB`;

/** Settings → Streams: one fixed gain per station, so none jumps out. */
export function Loudness() {
  const [st, setSt] = useState<LoudnessState | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [open, setOpen] = useState(false);

  const load = useCallback(() => {
    api.loudness().then(setSt).catch(() => undefined);
  }, []);
  useEffect(() => {
    load();
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [load]);

  const run = async (job: Promise<LoudnessState>) => {
    setBusy(true);
    setError(null);
    try {
      setSt(await job);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    } finally {
      setBusy(false);
    }
  };

  if (!st) return null;
  const done = st.stations.filter((s) => s.lufs !== null).length;
  const failed = st.stations.filter((s) => s.failed).length;
  const total = st.stations.length;
  // Loudest first: what this is about. Unmeasured ones last.
  const rows = [...st.stations].sort((a, b) => (b.lufs ?? -99) - (a.lufs ?? -99) || a.name.localeCompare(b.name));

  return (
    <section className="min-w-0 lg:col-span-2">
      <h3 className="mb-1 font-display text-xs uppercase tracking-[0.2em] text-mist">Equal loudness</h3>
      <div className="space-y-3 rounded-xl bg-black/20 px-3 py-2.5">
        <div className="flex items-center justify-between gap-3">
          <div className="min-w-0">
            <p className="font-medium">Same loudness on every station</p>
            <p className="text-xs text-mist">
              Each station gets one fixed volume correction. Nothing is compressed. Everything plays a little quieter, so
              turn the volume up once.
            </p>
          </div>
          <Switch on={st.enabled} busy={busy} label="Equal loudness" onClick={() => void run(api.setLoudness({ enabled: !st.enabled }))} />
        </div>
        {st.enabled && (
          <>
            <div className="flex flex-wrap items-center gap-1.5" role="group" aria-label="Level">
              {LEVELS.map((l) => (
                <button
                  key={l.id}
                  type="button"
                  disabled={busy}
                  aria-pressed={st.target === l.id}
                  onClick={() => void run(api.setLoudness({ target: l.id }))}
                  className={`rounded-lg px-3 py-1.5 text-xs ${st.target === l.id ? "bg-[var(--accent)] text-white" : "bg-white/5 text-mist hover:text-white"}`}
                >
                  {l.label}
                </button>
              ))}
              <span className="ml-1 text-xs text-mist">Playing now: {db(st.playing_gain)}</span>
            </div>
            <p className="text-xs text-mist">
              “Most even” leaves the most room to raise quiet stations, and plays the quietest overall.
            </p>
            <div className="flex items-center justify-between gap-3 text-xs text-mist">
              <p className="flex min-w-0 items-center gap-1.5">
                {st.measuring.length > 0 && <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" />}
                <span className="truncate">
                  {done} of {total} stations measured
                  {failed ? `, ${failed} not answering` : ""}
                  {st.measuring.length ? ` · ${st.measuring.join(", ")}` : ""}
                </span>
              </p>
              <button type="button" className="shrink-0 hover:text-white" aria-expanded={open} onClick={() => setOpen(!open)}>
                {open ? "Hide" : "Show all"}
              </button>
            </div>
            {open && (
              <>
                <ul className="max-h-72 divide-y divide-white/5 overflow-y-auto pr-1 text-xs">
                  {rows.map((s) => (
                    <li key={s.id} className="flex items-center gap-3 py-1.5">
                      <span className="min-w-0 flex-1 truncate">{s.name}</span>
                      {s.lufs === null || s.gain === null ? (
                        <span className="text-mist">{s.failed ? "not answering" : `waiting (${db(st.typical_gain)})`}</span>
                      ) : (
                        <>
                          {(s.short ?? 0) >= 1 && (
                            <span className="text-mist" title="Its loud moments leave no room to raise it further">
                              stays {s.short!.toFixed(0)} dB quieter
                            </span>
                          )}
                          <span className="w-16 text-right tabular-nums">{db(s.gain)}</span>
                        </>
                      )}
                      <button
                        type="button"
                        aria-label={`Measure ${s.name} again`}
                        title="Measure again"
                        disabled={busy}
                        onClick={() => void run(api.measureLoudness(s.id))}
                        className="text-mist hover:text-white"
                      >
                        <RefreshCw className="h-3.5 w-3.5" />
                      </button>
                    </li>
                  ))}
                </ul>
                <button type="button" disabled={busy} onClick={() => void run(api.measureLoudness())} className="text-xs text-mist hover:text-white">
                  Measure all again
                </button>
              </>
            )}
          </>
        )}
        {error && <p className="text-xs text-red-300">{error}</p>}
      </div>
    </section>
  );
}
