import { AlarmClock, BellRing, Moon, Power } from "lucide-react";
import { useState } from "react";
import { api } from "../api/client";
import { clock } from "../lib/clock";
import type { SleepAction, TimersStatus } from "../types";

export const SLEEP_ACTIONS: { id: SleepAction; label: string; running: string }[] = [
  { id: "fade", label: "Fade out and stop", running: "Fades out and stops in" },
  { id: "stop", label: "Stop at once", running: "Stops in" },
  { id: "shutdown", label: "Shut down the Raspberry Pi", running: "The Raspberry Pi shuts down in" },
];

/** "in 7 h 20 min", for a moment the box computed (no timezone maths here). */
export function until(at: number): string {
  const min = Math.max(0, Math.round((at * 1000 - Date.now()) / 60000));
  if (min < 1) return "in a moment";
  if (min < 60) return `in ${min} min`;
  if (min < 48 * 60) return `in ${Math.floor(min / 60)} h ${min % 60} min`;
  return `in ${Math.round(min / 1440)} days`;
}

/** Header: what is set (sleep timer, next alarm). A tap opens Settings → Utilities. */
export function TimerIcons({ timers, onOpen }: { timers?: TimersStatus; onOpen: () => void }) {
  if (!timers) return null;
  const { sleep_left: left, sleep_action: action, next, ring } = timers;
  const pill =
    "flex items-center gap-1 rounded-full bg-white/5 px-2.5 py-1.5 text-[11px] font-medium tabular-nums text-[var(--accent)] transition-colors hover:bg-white/10";
  const SleepIcon = action === "shutdown" ? Power : Moon;
  return (
    <>
      {left != null && (
        <button type="button" onClick={onOpen} className={pill} title="Sleep timer" aria-label={`Sleep timer, ${Math.ceil(left / 60)} minutes left`}>
          <SleepIcon className="h-3.5 w-3.5" />
          {Math.ceil(left / 60)}m
        </button>
      )}
      {(next || ring) && (
        <button
          type="button"
          onClick={onOpen}
          className={pill}
          title={next ? `Next alarm ${next.time}, ${until(next.at)}` : "Alarm"}
          aria-label={next ? `Next alarm at ${next.time}` : "Alarm"}
        >
          <AlarmClock className="h-3.5 w-3.5" />
          {next && <span className="hidden sm:inline">{next.time}</span>}
        </button>
      )}
    </>
  );
}

/** Under the playback controls, only while something is going on: an alarm
 *  ringing or snoozed, or the sleep timer running. */
export function SleepAlarm({ timers, onChange }: { timers?: TimersStatus; onChange: () => void }) {
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const run = async (job: () => Promise<unknown>) => {
    setBusy(true);
    setError(null);
    try {
      await job();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    } finally {
      setBusy(false);
      onChange();
    }
  };

  const ring = timers?.ring;
  const left = timers?.sleep_left;
  if (!ring && left == null) return null;
  const chip =
    "rounded-lg bg-white/5 px-3 py-1.5 text-xs text-mist transition-colors hover:bg-white/10 hover:text-white disabled:opacity-50";
  const SleepIcon = timers?.sleep_action === "shutdown" ? Power : Moon;

  return (
    <div className="glass rounded-2xl px-4 py-3">
      {ring ? (
        <div className="flex flex-wrap items-center justify-between gap-3">
          <div className="flex min-w-0 items-center gap-3">
            <BellRing className={`h-5 w-5 shrink-0 text-[var(--accent)] ${ring.phase === "ringing" ? "animate-pulse" : ""}`} />
            <div className="min-w-0">
              <p className="truncate text-sm font-medium">{ring.name || `Alarm ${ring.time}`}</p>
              <p className="text-xs text-mist">
                {ring.phase === "snoozed"
                  ? `Snoozed, again in ${clock(ring.again_in ?? 0)}`
                  : ring.phase === "ringing"
                    ? ring.trial
                      ? "Trying it out. Stop brings back what was playing"
                      : "Ringing"
                    : "Starting. Trying until something plays"}
              </p>
            </div>
          </div>
          <div className="flex gap-2">
            {ring.phase !== "snoozed" && (
              <button
                type="button"
                disabled={busy}
                onClick={() => void run(api.snoozeAlarm)}
                className="rounded-xl bg-white/10 px-5 py-3 text-sm font-medium hover:bg-white/20 disabled:opacity-50"
              >
                Snooze {ring.snooze_min} min
              </button>
            )}
            <button
              type="button"
              disabled={busy}
              onClick={() => void run(api.dismissAlarm)}
              className="rounded-xl bg-[var(--accent)] px-5 py-3 text-sm font-medium text-white disabled:opacity-50"
            >
              {ring.phase === "snoozed" ? "Cancel alarm" : "Stop"}
            </button>
          </div>
        </div>
      ) : (
        left != null && (
          <div className="flex flex-wrap items-center justify-between gap-3">
            <p className="flex min-w-0 items-center gap-2 text-sm">
              <SleepIcon className="h-4 w-4 shrink-0 text-[var(--accent)]" />
              <span>
                {SLEEP_ACTIONS.find((a) => a.id === timers?.sleep_action)?.running ?? "Stops in"}{" "}
                <span className="font-medium tabular-nums">{clock(left)}</span>
              </span>
            </p>
            <div className="flex gap-2">
              <button type="button" disabled={busy} className={chip} onClick={() => void run(() => api.setSleep(Math.ceil(left / 60) + 10))}>
                +10 min
              </button>
              <button type="button" disabled={busy} className={chip} onClick={() => void run(() => api.setSleep(0))}>
                Cancel
              </button>
            </div>
          </div>
        )
      )}
      {error && <p className="mt-2 text-xs text-red-300">{error}</p>}
    </div>
  );
}
