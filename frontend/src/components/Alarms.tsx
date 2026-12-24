import { Loader2, Pencil, Plus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { Alarm, AlarmInput, AlarmSource, TimersState } from "../types";
import { Switch } from "./CodecZero";
import { DeleteButton } from "./DeleteButton";
import { AlarmSourcePicker, CHIME, field, loadSources, type Sources } from "./AlarmSourcePicker";
import { until } from "./SleepAlarm";

export const DAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"];

export function daysText(days: number[]): string {
  const key = days.join("");
  if (!key) return "Once";
  if (key === "0123456") return "Every day";
  if (key === "01234") return "Weekdays";
  if (key === "56") return "Weekend";
  return days.map((d) => DAYS[d]).join(", ");
}

function AlarmForm({ start, onSave, onCancel }: { start: AlarmInput; onSave: (a: AlarmInput) => Promise<void>; onCancel: () => void }) {
  const [a, setA] = useState(start);
  const [sources, setSources] = useState<Sources | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [source, setSource] = useState<AlarmSource | null>(start.source.name ? start.source : null);
  // Without a backup it is the chime.
  const [backup, setBackup] = useState<AlarmSource | null>(start.backup ?? CHIME);
  useEffect(() => {
    void loadSources().then(setSources);
  }, []);
  const set = (part: Partial<AlarmInput>) => setA((old) => ({ ...old, ...part }));
  const number = (key: "ramp_min" | "stop_after_min" | "snooze_min", label: string, options: number[], word = (n: number) => `${n} min`) => (
    <label className="block space-y-1 text-xs text-mist">
      <span>{label}</span>
      <select className={field} value={a[key]} onChange={(e) => set({ [key]: Number(e.target.value) })}>
        {[...new Set([...options, a[key]])].sort((x, y) => x - y).map((n) => (
          <option key={n} value={n}>
            {word(n)}
          </option>
        ))}
      </select>
    </label>
  );

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!source) {
          setError("Choose what to play");
          return;
        }
        if (!backup) {
          setError("Choose what to play if that doesn't, or the chime");
          return;
        }
        setBusy(true);
        setError(null);
        onSave({ ...a, source, backup: backup.type === "chime" ? null : backup, enabled: true }).catch((err) => {
          setError(err instanceof Error ? err.message : "Could not save");
          setBusy(false);
        });
      }}
    >
      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1 text-xs text-mist">
          <span>Time</span>
          <input type="time" required className={`${field} text-lg`} value={a.time} onChange={(e) => set({ time: e.target.value })} />
        </label>
        <label className="block space-y-1 text-xs text-mist">
          <span>Name (optional)</span>
          <input className={`${field} h-11`} maxLength={60} value={a.name} onChange={(e) => set({ name: e.target.value })} />
        </label>
      </div>
      <div>
        <div className="flex gap-1.5">
          {DAYS.map((d, i) => {
            const on = a.days.includes(i);
            return (
              <button
                key={d}
                type="button"
                aria-pressed={on}
                onClick={() => set({ days: on ? a.days.filter((x) => x !== i) : [...a.days, i].sort() })}
                className={`min-w-0 flex-1 rounded-lg py-2 text-xs ${on ? "bg-[var(--accent)] text-white" : "bg-white/5 text-mist hover:text-white"}`}
              >
                {d}
              </button>
            );
          })}
        </div>
        <p className="mt-1 text-xs text-mist">{a.days.length ? daysText(a.days) : "No day chosen: rings once"}</p>
      </div>
      <AlarmSourcePicker label="Play" sources={sources} value={source} onChange={setSource} />
      <AlarmSourcePicker label="If that doesn't play" sources={sources} value={backup} onChange={setBackup} />
      <label className="block space-y-1 text-xs text-mist">
        <span>Volume: {a.volume} %</span>
        <input
          type="range"
          min={5}
          max={100}
          step={5}
          value={a.volume}
          onChange={(e) => set({ volume: Number(e.target.value) })}
          className="w-full accent-[var(--accent)]"
        />
      </label>
      <div className="grid grid-cols-3 gap-3">
        {number("ramp_min", "Rises over", [0, 1, 3, 5, 10, 20], (n) => (n ? `${n} min` : "At once"))}
        {number("snooze_min", "Snooze", [5, 10, 15])}
        {number("stop_after_min", "Stops after", [15, 30, 60, 120, 240])}
      </div>
      {error && <p className="text-xs text-red-300">{error}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className="rounded-lg bg-white/5 px-4 py-2 text-sm text-mist hover:text-white">
          Cancel
        </button>
        <button type="submit" disabled={busy} className="rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          Save alarm
        </button>
      </div>
    </form>
  );
}

const NEW: AlarmInput = {
  name: "",
  time: "07:00",
  days: [0, 1, 2, 3, 4],
  enabled: true,
  source: { type: "chime", name: "" },
  backup: null,
  volume: 40,
  ramp_min: 3,
  stop_after_min: 60,
  snooze_min: 10,
};

/** Settings → Utilities → Alarms. `version` changes when an alarm rang or ended. */
export function Alarms({ version }: { version: string }) {
  const [st, setSt] = useState<TimersState | null>(null);
  const [edit, setEdit] = useState<Alarm | "new" | null>(null);
  const [armed, setArmed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .timers()
      .then(setSt)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load the alarms"));
  }, []);
  useEffect(load, [load, version]);

  const run = async (job: Promise<TimersState>) => {
    setError(null);
    try {
      setSt(await job);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    }
  };

  const here = Intl.DateTimeFormat().resolvedOptions().timeZone;
  // Compared by the clock, not the name: Berlin and Paris are the same time.
  const otherTime = st && -new Date().getTimezoneOffset() !== st.clock.offset_min;

  return (
    <section>
      <h3 className="mb-2 font-display text-xs uppercase tracking-[0.2em] text-mist">
        {edit === null ? "Alarms" : edit === "new" ? "New alarm" : "Edit alarm"}
      </h3>
      {!st ? (
        error ? <p className="text-sm text-red-300">{error}</p> : <Loader2 className="mx-auto h-5 w-5 animate-spin text-mist" />
      ) : edit !== null ? (
        <AlarmForm
          start={edit === "new" ? NEW : edit}
          onCancel={() => setEdit(null)}
          onSave={async (a) => {
            setSt(await api.saveAlarm(a, edit === "new" ? undefined : edit.id));
            setEdit(null);
          }}
        />
      ) : (
        <div className="space-y-3">
          {otherTime && (
            <div className="flex items-center justify-between gap-3 rounded-xl bg-amber-400/10 p-3 text-xs">
              <p>
                The box's clock says {st.clock.time} ({st.clock.timezone}). Alarms ring by that clock.
              </p>
              <button type="button" onClick={() => void run(api.setTimezone(here))} className="shrink-0 rounded-lg bg-white/10 px-3 py-1.5 hover:bg-white/20">
                Use {here}
              </button>
            </div>
          )}
          {st.alarms.map((a) => (
            <div key={a.id} className="flex items-center gap-3 rounded-xl bg-black/20 px-3 py-2.5">
              <div className={`min-w-0 flex-1 ${a.enabled ? "" : "opacity-50"}`}>
                <p>
                  <span className="font-display text-xl font-semibold">{a.time}</span>
                  <span className="ml-2 text-xs text-mist">
                    {daysText(a.days)}
                    {a.next_at ? ` · ${until(a.next_at)}` : ""}
                  </span>
                </p>
                <p className="truncate text-xs text-mist">
                  {a.name ? `${a.name} · ` : ""}
                  {a.source.type === "chime" ? "Chime" : a.source.name}
                </p>
              </div>
              <button
                type="button"
                title="Ring now, to hear what it does. Afterwards everything is as before"
                onClick={() => void run(api.tryAlarm(a.id))}
                className="rounded-lg bg-white/5 px-2.5 py-1.5 text-xs text-mist hover:text-white"
              >
                Try
              </button>
              <button type="button" aria-label="Edit" onClick={() => setEdit(a)} className="rounded-lg p-1.5 text-mist hover:text-white">
                <Pencil className="h-4 w-4" />
              </button>
              <DeleteButton
                what="alarm"
                armed={armed === a.id}
                onClick={() => {
                  if (armed === a.id) {
                    setArmed(null);
                    void run(api.deleteAlarm(a.id));
                    return;
                  }
                  setArmed(a.id);
                  window.setTimeout(() => setArmed((cur) => (cur === a.id ? null : cur)), 4000);
                }}
              />
              <Switch
                on={a.enabled}
                label={`Alarm ${a.time}`}
                onClick={() => {
                  const { id, next_at: _next, ...input } = a;
                  void run(api.saveAlarm({ ...input, enabled: !a.enabled }, id));
                }}
              />
            </div>
          ))}
          {st.alarms.length === 0 && <p className="py-2 text-sm text-mist">No alarms yet.</p>}
          <button
            type="button"
            onClick={() => setEdit("new")}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-white/5 py-2.5 text-sm hover:bg-white/10"
          >
            <Plus className="h-4 w-4" /> Add alarm
          </button>
          {st.bluetooth_only && st.alarms.some((a) => a.enabled) && (
            <p className="text-xs text-amber-200/90">
              The sound goes to a Bluetooth speaker. Many switch themselves off after a quiet while, and the box can't
              switch them on. Keep it powered, turn off its auto-off if it has one, or use a wired output.
            </p>
          )}
          {!st.clock.synchronized && (
            <p className="text-xs text-amber-200/90">The box hasn't got the time from the internet yet. After a power cut its clock may be late.</p>
          )}
          {!otherTime && <p className="text-xs text-mist">Box time {st.clock.time}, {st.clock.timezone}.</p>}
          {error && <p className="text-xs text-red-300">{error}</p>}
        </div>
      )}
    </section>
  );
}
