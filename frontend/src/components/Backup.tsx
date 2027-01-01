import { Download, Loader2, Undo2, Upload } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { BackupCheck, BackupStatus } from "../types";

const when = (s: number) => new Date(s * 1000).toLocaleString(undefined, { dateStyle: "medium", timeStyle: "short" });
const failed = (e: unknown) => (e instanceof Error ? e.message : "That didn't work");
const button =
  "flex items-center gap-1.5 rounded-lg bg-white/5 px-3 py-2 text-xs text-mist transition-colors hover:bg-white/10 hover:text-white disabled:opacity-50";

/** Settings → System: every setting in one file, and back (docs/backup.md). */
export function Backup() {
  const [status, setStatus] = useState<BackupStatus | null>(null);
  const [file, setFile] = useState<(BackupCheck & { name: string }) | null>(null);
  const [picked, setPicked] = useState<Set<string>>(new Set());
  const [busy, setBusy] = useState<"check" | "restore" | null>(null);
  const [error, setError] = useState<string | null>(null);
  const input = useRef<HTMLInputElement>(null);
  const alive = useRef(true);

  const load = useCallback(() => api.backup().then(setStatus).catch(() => setStatus(null)), []);
  useEffect(() => {
    alive.current = true;
    void load();
    return () => {
      alive.current = false;
    };
  }, [load]);

  const choose = async (f?: File) => {
    if (!f) return;
    setBusy("check");
    setError(null);
    setFile(null);
    try {
      const got = await api.checkBackup(f);
      setFile({ ...got, name: f.name });
      setPicked(new Set(got.groups.filter((g) => g.selected).map((g) => g.id)));
    } catch (e) {
      setError(failed(e));
    } finally {
      setBusy(null);
    }
  };

  // The player restarts to take it over: wait for its verdict, then show it all anew.
  const run = async (start: () => Promise<unknown>) => {
    setBusy("restore");
    setError(null);
    const before = status?.last?.at ?? 0;
    try {
      await start();
      for (let i = 0; i < 60 && alive.current; i++) {
        await new Promise((r) => setTimeout(r, 2000));
        const s = await api.backup().catch(() => null);
        if (s?.last && s.last.at !== before) {
          window.location.reload();
          return;
        }
      }
      if (alive.current) setError("The player hasn't answered yet. Reload this page in a minute.");
    } catch (e) {
      setError(failed(e));
    }
    if (alive.current) setBusy(null);
  };

  const names = (ids: string[]) => ids.map((g) => status?.groups[g] ?? g).join(", ");
  const { last, undo } = status ?? {};
  return (
    <div className="space-y-3">
      <p className="text-xs text-mist">
        Stations with their logos, web links, playlists, FM presets, alarms, scheduled recordings, the equalizer and all
        settings. Recordings and music are not in it.
      </p>
      <div className="flex flex-wrap gap-2">
        <a href="/api/backup/file" download className={button}>
          <Download className="h-3.5 w-3.5" /> Back up
        </a>
        <button type="button" className={button} disabled={busy != null} onClick={() => input.current?.click()}>
          {busy === "check" ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Upload className="h-3.5 w-3.5" />} Restore from a file
        </button>
        <input
          ref={input}
          type="file"
          accept=".zip,application/zip"
          aria-label="Backup file"
          className="hidden"
          onChange={(e) => {
            void choose(e.target.files?.[0]);
            e.target.value = "";
          }}
        />
      </div>
      <p className="text-[11px] text-mist">
        Not in the file, for your safety: passwords, account cookies, MQTT certificates, the web login, WiFi and wired
        network settings. Bluetooth speakers must be paired again on a new card.
      </p>

      {file && (
        <div className="space-y-2 rounded-xl border border-white/10 bg-black/20 p-3">
          <p className="break-words text-sm">
            {file.name}
            <span className="block text-xs text-mist">
              From {file.host || "an unnamed box"}
              {file.created ? `, ${when(file.created)}` : ""}
            </span>
          </p>
          <fieldset disabled={busy != null} className="space-y-1.5">
            <legend className="mb-1 text-xs text-mist">These replace what is on this box now</legend>
            {file.groups.map((g) => (
              <label key={g.id} className="flex cursor-pointer items-start gap-2.5 rounded-lg bg-black/20 px-3 py-2">
                <input
                  type="checkbox"
                  checked={picked.has(g.id)}
                  onChange={(e) => {
                    const next = new Set(picked);
                    if (e.target.checked) next.add(g.id);
                    else next.delete(g.id);
                    setPicked(next);
                  }}
                  className="mt-1 accent-[var(--accent)]"
                />
                <span className="min-w-0 text-sm">
                  {g.label}
                  <span className="block break-words text-xs text-mist">
                    {g.detail}
                    {g.id === "hardware" && ": sound outputs and levels, displays, FM transmitter, station sync. Boards are not switched on or off."}
                  </span>
                  {g.refused > 0 && <span className="block text-xs text-amber-200/90">{g.refused} can't be used and will be left out</span>}
                </span>
              </label>
            ))}
          </fieldset>
          {!file.same_host && (
            <p className="text-xs text-amber-200/90">This file is from another box, so its own setup is not ticked.</p>
          )}
          <div className="flex flex-wrap gap-2 pt-1">
            <button
              type="button"
              disabled={busy != null || picked.size === 0}
              onClick={() => void run(() => api.restoreBackup(file.token, [...picked]))}
              className="rounded-lg bg-[var(--accent)] px-3 py-2 text-xs font-medium text-white disabled:opacity-50"
            >
              Restore and restart the player
            </button>
            <button type="button" className={button} disabled={busy != null} onClick={() => setFile(null)}>
              Cancel
            </button>
          </div>
        </div>
      )}

      {busy === "restore" && (
        <p role="status" className="flex items-center gap-2 text-xs text-mist">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Restoring. The sound stops for a moment and this page reloads by itself.
        </p>
      )}
      {last && busy == null && !file && (
        <div className="text-xs text-mist">
          <p className={last.error ? "text-red-300" : ""}>
            {last.error
              ? `The ${last.undo ? "undo" : "restore"} of ${when(last.at)} failed: ${last.error}`
              : `${last.undo ? "Undone" : "Restored"} ${when(last.at)}: ${names(last.groups)}`}
          </p>
          {last.notes.map((n) => (
            <p key={n} className="mt-1 text-amber-200/90">{n}</p>
          ))}
          {undo && (
            <button
              type="button"
              className={`${button} mt-2`}
              onClick={() => {
                if (confirm(`Put back what was here before ${when(undo.at)}? The player restarts.`)) void run(api.undoBackup);
              }}
            >
              <Undo2 className="h-3.5 w-3.5" /> {undo.redo ? "Restore again" : "Undo the restore"}
            </button>
          )}
        </div>
      )}
      {error && <p role="alert" className="text-xs text-red-300">{error}</p>}
    </div>
  );
}
