import { useState } from "react";
import { api } from "../api/client";
import { clock } from "../lib/clock";
import type { SchedulesStatus, SleepAction, TimersStatus } from "../types";
import { Alarms } from "./Alarms";
import { Schedules } from "./Schedules";
import { SLEEP_ACTIONS, until } from "./SleepAlarm";

const MINUTES = [15, 30, 45, 60, 90, 120];
const KEY = "safydo.sleepAction";

interface Props {
  timers?: TimersStatus;
  schedules?: SchedulesStatus;
}

interface TabProps extends Props {
  /** The format recordings are made in, and the way to its setting. */
  format?: string;
  onFormat: () => void;
}

function SleepTimer({ timers, schedules }: Props) {
  const [picked, setPicked] = useState<SleepAction>(() => {
    const kept = localStorage.getItem(KEY);
    return SLEEP_ACTIONS.find((a) => a.id === kept)?.id ?? "fade";
  });
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const left = timers?.sleep_left;
  const running = left != null;
  const action = (running && timers?.sleep_action) || picked;

  const set = async (minutes: number, what?: SleepAction) => {
    setBusy(true);
    setError(null);
    try {
      await api.setSleep(minutes, what);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    } finally {
      setBusy(false);
    }
  };

  const chip = "rounded-lg bg-white/5 px-3 py-2 text-sm text-mist transition-colors hover:bg-white/10 hover:text-white disabled:opacity-50";
  return (
    <section>
      <h3 className="mb-2 font-display text-xs uppercase tracking-[0.2em] text-mist">Sleep timer</h3>
      <fieldset className="space-y-1.5">
        <legend className="mb-1 text-xs text-mist">When the time is up</legend>
        {SLEEP_ACTIONS.map((a) => (
          <label key={a.id} className="flex cursor-pointer items-center gap-2.5 rounded-lg bg-black/20 px-3 py-2">
            <input
              type="radio"
              name="sleep-action"
              checked={action === a.id}
              disabled={busy}
              onChange={() => {
                setPicked(a.id);
                localStorage.setItem(KEY, a.id);
                // Running already: same time, new ending.
                if (left != null) void set(Math.max(1, Math.round(left / 60)), a.id);
              }}
              className="accent-[var(--accent)]"
            />
            {a.label}
          </label>
        ))}
      </fieldset>
      {action === "shutdown" && (
        <p className="mt-2 text-xs text-amber-200/90">
          The music fades out first. To switch the box on again, unplug its power and plug it back in.
          {timers?.next ? ` While it is off, the alarm at ${timers.next.time} (${until(timers.next.at)}) can't ring.` : ""}
          {schedules?.running.length ? " A recording that is running is finished before that." : ""}
          {schedules?.next ? ` "${schedules.next.name}" (${until(schedules.next.at)}) can't be recorded while it is off.` : ""}
        </p>
      )}
      <div className="mt-3 flex flex-wrap gap-2">
        {running ? (
          <>
            <span className="rounded-lg bg-[var(--accent)] px-3 py-2 text-sm font-medium tabular-nums text-white">{clock(left)}</span>
            <button type="button" disabled={busy} className={chip} onClick={() => void set(Math.ceil(left / 60) + 10)}>
              +10 min
            </button>
            <button type="button" disabled={busy} className={chip} onClick={() => void set(0)}>
              Cancel
            </button>
          </>
        ) : (
          MINUTES.map((m) => (
            <button key={m} type="button" disabled={busy} className={chip} onClick={() => void set(m, picked)}>
              {m} min
            </button>
          ))
        )}
      </div>
      {error && <p className="mt-2 text-xs text-red-300">{error}</p>}
    </section>
  );
}

/** Settings → Utilities: things that happen at a time. */
export function Utilities({ timers, schedules, format, onFormat }: TabProps) {
  return (
    <>
      <Alarms version={`${timers?.next?.at}/${timers?.ring?.phase}`} />
      <SleepTimer timers={timers} schedules={schedules} />
      <Schedules version={`${schedules?.next?.at}/${schedules?.running.map((r) => r.schedule_id).join()}`} running={schedules?.running} format={format} onFormat={onFormat} />
    </>
  );
}
