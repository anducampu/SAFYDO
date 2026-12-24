import { Download, Loader2, RefreshCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { UpdateStatus } from "../types";

const when = (s: number) => new Date(s * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const failed = (e: unknown) => (e instanceof Error ? e.message : "That didn't work");
const PHASES: Record<string, string> = {
  downloading: "Downloading",
  installing: "Installing. The sound stops for a moment",
  checking: "Checking that the player came up",
  "going back": "The new version didn't start. Putting the old one back",
};

/** Settings → System: the newest version from GitHub (docs/update.md). */
export function SoftwareUpdate() {
  const [status, setStatus] = useState<UpdateStatus | null>(null);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const ranWith = useRef<number | null>(null); // the last result's time when the update started

  const load = useCallback(() => api.update().then(setStatus).catch(() => undefined), []);
  useEffect(() => void load(), [load]);

  // The player restarts in the middle, so no answer for a while is normal.
  const phase = status?.phase ?? null;
  const at = status?.last?.at ?? 0;
  useEffect(() => {
    if (phase) {
      ranWith.current ??= at;
      const t = window.setInterval(() => void load(), 2000);
      return () => window.clearInterval(t);
    }
    if (ranWith.current != null && at !== ranWith.current) window.location.reload();
    ranWith.current = null;
  }, [phase, at, load]);

  const run = async (call: () => Promise<UpdateStatus>) => {
    setError(null);
    try {
      setStatus(await call());
    } catch (e) {
      setError(failed(e));
    }
  };
  const check = async () => {
    setChecking(true);
    await run(() => api.checkUpdate());
    setChecking(false);
  };

  const { latest, last } = status ?? {};
  const problem = error ?? status?.error;
  return (
    <div className="space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm">
          Version {status?.installed || "unknown"}
          {latest && !latest.newer && <span className="block text-xs text-mist">This is the newest version</span>}
        </p>
        <button
          type="button"
          disabled={checking || phase != null}
          onClick={() => void check()}
          className="flex items-center gap-1.5 rounded-lg bg-white/5 px-3 py-2 text-xs text-mist transition-colors hover:bg-white/10 hover:text-white disabled:opacity-50"
        >
          {checking ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />} Check for updates
        </button>
      </div>

      {latest?.newer && !phase && (
        <div className="space-y-2 rounded-xl border border-white/10 bg-black/20 p-3">
          <p className="text-sm font-medium">Version {latest.version} is available</p>
          {latest.news.map((v) => (
            <div key={v.version} className="text-xs text-mist">
              {latest.news.length > 1 && <p className="text-white/80">{v.version}</p>}
              <ul className="list-disc space-y-0.5 break-words pl-4">
                {v.notes.map((n) => (
                  <li key={n}>{n}</li>
                ))}
              </ul>
            </div>
          ))}
          <p className="text-[11px] text-mist">
            Stations, settings and pairings stay. It usually takes a few minutes, and the sound stops for a moment. If the
            new version doesn't start, this one is put back.
          </p>
          <button
            type="button"
            onClick={() => {
              if (confirm(`Install version ${latest.version}? The player restarts.`)) void run(() => api.startUpdate(latest.sha));
            }}
            className="flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3 py-2 text-xs font-medium text-white"
          >
            <Download className="h-3.5 w-3.5" /> Install and restart the player
          </button>
        </div>
      )}

      {phase && (
        <p role="status" className="flex items-center gap-2 text-xs text-mist">
          <Loader2 className="h-3.5 w-3.5 shrink-0 animate-spin" /> {PHASES[phase] ?? "Working"}. Leave the box switched on.
        </p>
      )}
      {last && !phase && (
        <p className={`text-xs ${last.result === "ok" ? "text-mist" : "text-amber-200/90"}`}>
          {last.result === "ok" && `Updated to ${last.version} on ${when(last.at)}.`}
          {last.result === "back" && `Version ${last.version} did not start on ${when(last.at)}, so ${last.from || "the old version"} was put back.`}
          {last.result === "broken" && `The update to ${last.version} on ${when(last.at)} failed, and going back had problems too.`}
          {last.result === "ok" && last.reboot && " Restart the box once to finish it."}
        </p>
      )}
      {problem && !phase && <p role="alert" className="text-xs text-red-300">{problem}</p>}
    </div>
  );
}
