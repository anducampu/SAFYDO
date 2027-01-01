import { CircleDot } from "lucide-react";
import { useState } from "react";
import { api } from "../api/client";
import { clock } from "../lib/clock";
import type { SchedulesStatus } from "../types";
import { bytes } from "./RecordingsPanel";
import { until } from "./SleepAlarm";

/** Header: a scheduled recording is set, or running. A tap opens Settings → Utilities. */
export function ScheduleIcon({ schedules, onOpen }: { schedules?: SchedulesStatus; onOpen: () => void }) {
  const running = schedules?.running.length ?? 0;
  const next = schedules?.next;
  if (!running && !next) return null;
  return (
    <button
      type="button"
      onClick={onOpen}
      title={running ? "Recording now" : `Next recording ${next?.time}, ${until(next?.at ?? 0)}`}
      aria-label={running ? "Recording now" : `Next recording at ${next?.time}`}
      className={`flex items-center gap-1 rounded-full bg-white/5 px-2.5 py-1.5 text-[11px] font-medium tabular-nums transition-colors hover:bg-white/10 ${
        running ? "text-red-400" : "text-[var(--accent)]"
      }`}
    >
      <CircleDot className={`h-3.5 w-3.5 ${running ? "animate-pulse" : ""}`} />
      <span className="hidden sm:inline">{running ? "REC" : next?.time}</span>
    </button>
  );
}

/** Under the playback controls, only while a scheduled recording runs. */
export function RecordingNow({ schedules, onChange }: { schedules?: SchedulesStatus; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  if (!schedules?.running.length) return null;

  const stop = async (id: string) => {
    setBusy(true);
    setError(null);
    try {
      await api.stopSchedule(id);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    } finally {
      setBusy(false);
      onChange();
    }
  };

  return (
    <div className="glass space-y-3 rounded-2xl px-4 py-3">
      {schedules.running.map((r) => (
        <div key={`${r.schedule_id}${r.started_at}`} className="flex items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <CircleDot className={`h-5 w-5 shrink-0 text-red-400 ${r.phase === "recording" ? "animate-pulse" : ""}`} />
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{r.label}</p>
              <p className="text-xs tabular-nums text-mist">
                {r.phase === "recording"
                  ? `Recording, ${clock(r.left)} left · ${bytes(r.bytes)}`
                  : r.phase === "saving"
                    ? "Saving the file"
                    : r.phase === "retrying"
                      ? `${r.error ?? "Nothing arrives"}. Trying again`
                      : "Starting"}
              </p>
            </div>
          </div>
          {r.phase !== "saving" && (
            <button
              type="button"
              disabled={busy}
              onClick={() => void stop(r.schedule_id)}
              className="shrink-0 rounded-lg bg-white/5 px-3 py-1.5 text-xs text-mist transition-colors hover:bg-white/10 hover:text-white disabled:opacity-50"
            >
              Stop recording
            </button>
          )}
        </div>
      ))}
      {schedules.shutdown_after && <p className="text-xs text-amber-200/90">The Raspberry Pi shuts down after this, unless something plays.</p>}
      {error && <p className="text-xs text-red-300">{error}</p>}
    </div>
  );
}
