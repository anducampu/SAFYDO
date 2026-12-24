import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { StationSyncState } from "../types";
import { Switch } from "./CodecZero";

/** Settings → Sources: the same stations on two SAFYDO boxes, both ways. */
export function StationSync() {
  const [st, setSt] = useState<StationSyncState | null>(null);
  const [host, setHost] = useState<string | null>(null); // null: not edited
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const load = useCallback(() => {
    api.stationSync().then(setSt).catch(() => undefined);
  }, []);
  useEffect(() => {
    load();
    const t = window.setInterval(load, 5000);
    return () => window.clearInterval(t);
  }, [load]);

  const run = async (job: Promise<StationSyncState>) => {
    setBusy(true);
    setError(null);
    try {
      setSt(await job);
      setHost(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Could not save");
    } finally {
      setBusy(false);
    }
  };

  if (!st) return null;
  const address = host ?? st.host;
  const other = st.peer || st.host;

  let line = "Add, edit, hide, move or delete on either box and the other follows. Switch it on on one box only.";
  if (st.enabled) {
    if (st.held) line = "Waiting for your answer";
    else if (st.error) line = st.error;
    else if (st.last_ok) line = `In step with ${other} · checked ${new Date(st.last_ok * 1000).toLocaleTimeString()}${st.logos_left ? ` · ${st.logos_left} logos on their way` : ""}`;
    else line = `Connecting to ${other}…`;
  } else if (st.caller) {
    line = `${st.caller} keeps this box in step. Nothing to switch on here.`;
  }

  return (
    <div className="space-y-2 rounded-xl bg-black/20 px-3 py-2.5 text-sm">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="font-medium">Same stations on another SAFYDO</p>
          <p className={`text-xs ${st.enabled && st.error ? "text-red-300" : "text-mist"}`}>{line}</p>
        </div>
        <Switch
          on={st.enabled}
          busy={busy || (!st.enabled && !address.trim())}
          label="Sync stations with another SAFYDO"
          onClick={() => void run(api.setStationSync({ enabled: !st.enabled, host: address }))}
        />
      </div>
      {(st.enabled || !st.caller) && (
        <form
          className="flex gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            void run(api.setStationSync({ host: address }));
          }}
        >
          <input
            value={address}
            onChange={(e) => setHost(e.target.value)}
            placeholder="192.168.2.50 or safydo-zero.local"
            aria-label="Address of the other SAFYDO"
            autoCapitalize="none"
            spellCheck={false}
            className="min-w-0 flex-1 rounded-lg bg-white/5 px-3 py-1.5 text-xs text-white placeholder:text-mist/60"
          />
          {host !== null && host !== st.host && (
            <button type="submit" disabled={busy} className="rounded-lg bg-white/5 px-3 py-1.5 text-xs text-mist hover:bg-white/10 hover:text-white disabled:opacity-50">
              Save
            </button>
          )}
        </form>
      )}
      {st.enabled && (
        <div className="flex items-center justify-between gap-3">
          <p className="text-xs text-mist">Favorites too (off: each box keeps its own hearts)</p>
          <Switch
            on={st.favorites}
            busy={busy}
            label="Sync favorites too"
            onClick={() => void run(api.setStationSync({ favorites: !st.favorites }))}
          />
        </div>
      )}
      {st.enabled && st.held && (
        <div className="space-y-2 rounded-lg bg-amber-400/10 p-2 text-xs">
          <p>
            {st.held.count} stations were deleted on {st.held.deleted_on}: {st.held.names.join(", ")}
            {st.held.count > st.held.names.length ? "…" : ""}
          </p>
          <div className="flex gap-2">
            <button type="button" onClick={() => void run(api.resolveStationSync(false, st.held!.token))} className="rounded-lg bg-white/10 px-3 py-1.5 hover:bg-white/20">
              Bring them back
            </button>
            <button type="button" onClick={() => void run(api.resolveStationSync(true, st.held!.token))} className="rounded-lg bg-red-500/20 px-3 py-1.5 text-red-200 hover:bg-red-500/30">
              Delete on both
            </button>
          </div>
        </div>
      )}
      {error && <p className="text-xs text-red-300">{error}</p>}
    </div>
  );
}
