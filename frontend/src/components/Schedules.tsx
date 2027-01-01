import { CircleDot, Loader2, Pencil, Plus } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { RecordSource, Schedule, ScheduleInput, SchedulesState, SchedulesStatus } from "../types";
import { Switch } from "./CodecZero";
import { DeleteButton } from "./DeleteButton";
import { AlarmSourcePicker, field, loadSources, type Sources } from "./AlarmSourcePicker";
import { DAYS, daysText } from "./Alarms";
import { until } from "./SleepAlarm";

const toMin = (t: string) => Number(t.slice(0, 2)) * 60 + Number(t.slice(3, 5));
const plus = (t: string, minutes: number) => {
  const at = (toMin(t) + minutes) % 1440;
  return `${String(Math.floor(at / 60)).padStart(2, "0")}:${String(at % 60).padStart(2, "0")}`;
};
const length = (minutes: number) => [minutes >= 60 && `${Math.floor(minutes / 60)} h`, minutes % 60 && `${minutes % 60} min`].filter(Boolean).join(" ");
const dateText = (iso: string) =>
  new Date(`${iso}T12:00:00`).toLocaleDateString(undefined, { weekday: "short", day: "numeric", month: "short" });

/** The box's own date (its timezone may not be this browser's). */
function boxToday(offsetMin: number): string {
  return new Date(Date.now() + offsetMin * 60000).toISOString().slice(0, 10);
}

function lastText(last: NonNullable<Schedule["last"]>): string {
  if (!last.ok) return `Last one failed: ${last.error ?? "nothing was recorded"}`;
  const got = Math.round((last.seconds ?? 0) / 60);
  const planned = Math.round((last.planned ?? 0) / 60);
  const day = new Date(last.at * 1000).toLocaleDateString(undefined, { day: "numeric", month: "short" });
  if (last.reason === "stopped") return `Recorded ${day}, ${length(got) || "under 1 min"} (stopped by hand)`;
  if (last.reason === "the disk is nearly full") return `Recorded ${day}, ${length(got)}: the disk is nearly full`;
  return `Recorded ${day}, ${length(got) || "under 1 min"}${planned - got > 1 ? ` of ${length(planned)}` : ""}`;
}

function ScheduleForm({
  start,
  today,
  onSave,
  onCancel,
}: {
  start: ScheduleInput;
  today: string;
  onSave: (s: ScheduleInput) => Promise<void>;
  onCancel: () => void;
}) {
  const [s, setS] = useState({ ...start, date: start.date && start.date >= today ? start.date : today });
  const [end, setEnd] = useState(plus(start.time, start.minutes));
  const [source, setSource] = useState<RecordSource | null>(start.source.name ? start.source : null);
  const [sources, setSources] = useState<Sources | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  useEffect(() => {
    void loadSources().then(setSources);
  }, []);
  const set = (part: Partial<ScheduleInput>) => setS((old) => ({ ...old, ...part }) as typeof old);
  const minutes = s.time && end ? (toMin(end) - toMin(s.time) + 1440) % 1440 : 0;

  return (
    <form
      className="space-y-4"
      onSubmit={(e) => {
        e.preventDefault();
        if (!source) return setError("Choose what to record");
        if (!minutes || minutes > 720) return setError("A recording takes from 1 minute to 12 hours");
        setBusy(true);
        setError(null);
        onSave({ ...s, source, minutes, date: s.days.length ? null : s.date, enabled: true }).catch((err) => {
          setError(err instanceof Error ? err.message : "Could not save");
          setBusy(false);
        });
      }}
    >
      <AlarmSourcePicker label="Record" liveOnly sources={sources} value={source} onChange={(v) => setSource(v as RecordSource | null)} />
      {source?.type === "radio" && (
        <p className="text-xs text-mist">
          The box has one tuner. While this records, FM stays on this frequency, also for whoever is listening. Anything else plays as usual.
        </p>
      )}
      {source?.type === "link" && <p className="text-xs text-mist">Recorded only if it is live at that time.</p>}
      <div className="grid grid-cols-2 gap-3">
        <label className="block space-y-1 text-xs text-mist">
          <span>From</span>
          <input
            type="time"
            required
            className={`${field} text-lg`}
            value={s.time}
            onChange={(e) => {
              // The end moves along: the show keeps its length.
              if (e.target.value && minutes) setEnd(plus(e.target.value, minutes));
              set({ time: e.target.value });
            }}
          />
        </label>
        <label className="block space-y-1 text-xs text-mist">
          <span>To{minutes ? ` (${length(minutes)})` : ""}</span>
          <input type="time" required className={`${field} text-lg`} value={end} onChange={(e) => setEnd(e.target.value)} />
        </label>
      </div>
      <div>
        <div className="flex gap-1.5">
          {DAYS.map((d, i) => {
            const on = s.days.includes(i);
            return (
              <button
                key={d}
                type="button"
                aria-pressed={on}
                onClick={() => set({ days: on ? s.days.filter((x) => x !== i) : [...s.days, i].sort() })}
                className={`min-w-0 flex-1 rounded-lg py-2 text-xs ${on ? "bg-[var(--accent)] text-white" : "bg-white/5 text-mist hover:text-white"}`}
              >
                {d}
              </button>
            );
          })}
        </div>
        {s.days.length ? (
          <p className="mt-1 text-xs text-mist">{daysText(s.days)}</p>
        ) : (
          <label className="mt-2 flex items-center gap-3 text-xs text-mist">
            <span className="shrink-0">No day chosen: once, on</span>
            <input type="date" required min={today} className={field} value={s.date ?? today} onChange={(e) => set({ date: e.target.value })} />
          </label>
        )}
      </div>
      <label className="block space-y-1 text-xs text-mist">
        <span>Name (optional)</span>
        <input className={field} maxLength={60} placeholder={source?.name} value={s.name} onChange={(e) => set({ name: e.target.value })} />
      </label>
      {error && <p className="text-xs text-red-300">{error}</p>}
      <div className="flex justify-end gap-2">
        <button type="button" onClick={onCancel} className="rounded-lg bg-white/5 px-4 py-2 text-sm text-mist hover:text-white">
          Cancel
        </button>
        <button type="submit" disabled={busy} className="rounded-lg bg-[var(--accent)] px-4 py-2 text-sm font-medium text-white disabled:opacity-50">
          Save recording
        </button>
      </div>
    </form>
  );
}

const NEW: ScheduleInput = { name: "", time: "20:00", minutes: 60, days: [], date: null, enabled: true, source: { type: "station", id: "", name: "" } };

const FORMATS: Record<string, string> = {
  mp3: "MP3",
  opus: "Opus",
  flac: "FLAC",
  original: "original, as broadcast (FM as FLAC)",
};

interface SchedulesProps {
  version: string;
  running?: SchedulesStatus["running"];
  format?: string;
  /** Opens Settings → Recording. */
  onFormat: () => void;
}

/** Settings → Utilities → Scheduled recordings. `version` changes when one starts or ends. */
export function Schedules({ version, running, format, onFormat }: SchedulesProps) {
  const [st, setSt] = useState<SchedulesState | null>(null);
  const [edit, setEdit] = useState<Schedule | "new" | null>(null);
  const [armed, setArmed] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(() => {
    api
      .schedules()
      .then(setSt)
      .catch((e) => setError(e instanceof Error ? e.message : "Could not load the scheduled recordings"));
  }, []);
  useEffect(load, [load, version]);

  const run = async (job: Promise<SchedulesState>) => {
    setError(null);
    try {
      setSt(await job);
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    }
  };

  return (
    <section>
      <h3 className="mb-2 font-display text-xs uppercase tracking-[0.2em] text-mist">
        {edit === null ? "Scheduled recordings" : edit === "new" ? "New scheduled recording" : "Edit scheduled recording"}
      </h3>
      {!st ? (
        error ? <p className="text-sm text-red-300">{error}</p> : <Loader2 className="mx-auto h-5 w-5 animate-spin text-mist" />
      ) : edit !== null ? (
        <ScheduleForm
          start={edit === "new" ? NEW : edit}
          today={boxToday(st.clock.offset_min)}
          onCancel={() => setEdit(null)}
          onSave={async (s) => {
            setSt(await api.saveSchedule(s, edit === "new" ? undefined : edit.id));
            setEdit(null);
          }}
        />
      ) : (
        <div className="space-y-3">
          {st.schedules.map((s) => {
            const now = running?.some((r) => r.schedule_id === s.id);
            return (
              <div key={s.id} className="flex items-center gap-3 rounded-xl bg-black/20 px-3 py-2.5">
                <div className={`min-w-0 flex-1 ${s.enabled || now ? "" : "opacity-60"}`}>
                  <p>
                    <span className="font-display text-xl font-semibold">{s.time}</span>
                    <span className="text-sm text-mist"> – {plus(s.time, s.minutes)}</span>
                    <span className="ml-2 text-xs text-mist">
                      {s.days.length ? daysText(s.days) : s.date ? dateText(s.date) : ""}
                      {s.next_at && !now ? ` · ${until(s.next_at)}` : ""}
                    </span>
                  </p>
                  <p className="truncate text-xs text-mist">
                    {s.name ? `${s.name} · ` : ""}
                    {s.source.name}
                  </p>
                  {now ? (
                    <p className="flex items-center gap-1.5 text-xs text-red-400">
                      <CircleDot className="h-3 w-3 animate-pulse" /> Recording now
                    </p>
                  ) : (
                    s.last && <p className={`text-xs ${s.last.ok ? "text-mist" : "text-amber-200/90"}`}>{lastText(s.last)}</p>
                  )}
                </div>
                {now && (
                  <button
                    type="button"
                    onClick={() => void run(api.stopSchedule(s.id))}
                    className="rounded-lg bg-white/5 px-2.5 py-1.5 text-xs text-mist hover:text-white"
                  >
                    Stop
                  </button>
                )}
                <button type="button" aria-label="Edit" onClick={() => setEdit(s)} className="rounded-lg p-1.5 text-mist hover:text-white">
                  <Pencil className="h-4 w-4" />
                </button>
                <DeleteButton
                  what="scheduled recording"
                  armed={armed === s.id}
                  onClick={() => {
                    if (armed === s.id) {
                      setArmed(null);
                      void run(api.deleteSchedule(s.id));
                      return;
                    }
                    setArmed(s.id);
                    window.setTimeout(() => setArmed((cur) => (cur === s.id ? null : cur)), 4000);
                  }}
                />
                {(s.enabled || s.days.length > 0) && (
                  <Switch
                    on={s.enabled}
                    label={`Recording at ${s.time}`}
                    onClick={() => {
                      const { id, next_at: _next, recording: _rec, last: _last, ...input } = s;
                      void run(api.saveSchedule({ ...input, enabled: !s.enabled }, id));
                    }}
                  />
                )}
              </div>
            );
          })}
          {st.schedules.length === 0 && (
            <p className="py-2 text-sm text-mist">
              Records a live show at its time: a station, FM, or a live web link. Nothing is played out loud, and what you listen to goes on.
            </p>
          )}
          <button
            type="button"
            onClick={() => setEdit("new")}
            className="flex w-full items-center justify-center gap-2 rounded-xl bg-white/5 py-2.5 text-sm hover:bg-white/10"
          >
            <Plus className="h-4 w-4" /> Add recording
          </button>
          <p className="text-xs text-mist">
            Format: {FORMATS[format ?? ""] ?? "as set"}.{" "}
            <button type="button" onClick={onFormat} className="underline hover:text-white">
              Change it in Recording
            </button>
            . The files are in the Recordings panel.
          </p>
          {error && <p className="text-xs text-red-300">{error}</p>}
        </div>
      )}
    </section>
  );
}
