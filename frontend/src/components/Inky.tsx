import { FileText } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { GpioSummary, InkyState } from "../types";
import { Switch } from "./CodecZero";

function Choice<T extends string | number>(props: {
  label: string;
  value: T;
  options: { id: T; label: string }[];
  disabled: boolean;
  onPick: (id: T) => void;
}) {
  return (
    <div className={`flex items-center gap-3 py-2 ${props.disabled ? "opacity-40" : ""}`}>
      <span className="w-20 shrink-0 text-xs text-mist">{props.label}</span>
      <div className="flex flex-1 gap-1.5" role="radiogroup" aria-label={props.label}>
        {props.options.map((o) => (
          <button
            key={o.id}
            type="button"
            role="radio"
            aria-checked={props.value === o.id}
            disabled={props.disabled}
            onClick={() => props.onPick(o.id)}
            className={`flex-1 rounded-full px-2 py-1 text-xs font-medium ${
              props.value === o.id ? "bg-[var(--accent)] text-ink" : "bg-white/10"
            }`}
          >
            {o.label}
          </button>
        ))}
      </div>
    </div>
  );
}

function statusLine(s: InkyState): string {
  if (!s.enabled) {
    if (s.refusal) return s.refusal;
    if (s.maybe) return "A board holds GPIO 17 but didn't identify itself. Switch on only if it is an Inky pHAT.";
    return "Found. Switching on turns SPI on now and at every boot.";
  }
  if (s.refreshing) return "Refreshing: it flashes for a while, that's normal.";
  if (s.next_in > 0) return `New card in ${s.next_in > 90 ? `${Math.ceil(s.next_in / 60)} min` : `${s.next_in} s`}.`;
  if (s.refreshed_at) return `Last refreshed at ${new Date(s.refreshed_at * 1000).toLocaleTimeString()}.`;
  return "Up to date.";
}

/** Settings -> Hardware: the Inky pHAT e-paper (black/white/red).
 * Shown when it answered on the header, or is switched on. */
export function InkyHardware({ gpio, onChanged }: { gpio?: GpioSummary; onChanged: () => void }) {
  const [s, setS] = useState<InkyState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => api.inky().then(setS).catch(() => undefined), []);
  const scanned = gpio?.scanned_at;
  const active = gpio?.active_all?.join(",");
  const on = s?.enabled ?? false;
  useEffect(() => {
    void load();
    if (!on) return;
    const t = setInterval(() => {
      if (!document.hidden) void load();
    }, 5000);
    return () => clearInterval(t);
  }, [load, scanned, active, on]);

  const act = async (fn: () => Promise<InkyState>, reload = false) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await fn());
      if (reload) onChanged();
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  if (!s || (!s.enabled && !s.fitted && !s.maybe)) return null;
  const off = busy || !s.enabled;

  return (
    <section>
      <h3 className="mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist">
        <FileText className="h-3.5 w-3.5" /> Inky pHAT e-paper
      </h3>
      <div className="flex items-center justify-between gap-3 py-2 text-sm">
        <div className="min-w-0">
          <p className="font-medium">Show what's playing</p>
          <p className="text-xs text-mist">{statusLine(s)}</p>
        </div>
        <Switch
          on={s.enabled}
          busy={busy || (!s.enabled && !s.offered)}
          onClick={() => void act(() => api.inkyPower(!s.enabled), true)}
        />
      </div>
      {(err || s.error) && <p className="pb-2 text-xs text-amber-300">{err || s.error}</p>}
      <Choice
        label="Style"
        value={s.layout}
        options={s.layouts}
        disabled={off}
        onPick={(layout) => void act(() => api.inkyUpdate({ layout }))}
      />
      <Choice
        label="Files, every"
        value={s.refresh_min}
        options={s.refresh_choices.map((m) => ({ id: m, label: `${m} min` }))}
        disabled={off}
        onPick={(refresh_min) => void act(() => api.inkyUpdate({ refresh_min }))}
      />
      <Choice
        label="Turn"
        value={s.rotation}
        options={s.rotations.map((r) => ({ id: r, label: `${r}°` }))}
        disabled={off}
        onPick={(rotation) => void act(() => api.inkyUpdate({ rotation }))}
      />
      <p className="text-xs text-mist">
        For the black, white and red Inky pHATs (212x104 and 250x122) and the one with yellow too (250x122).
        {s.yellow && " The four-colour panel is new here and was never tried on a real one: please report how it looks on GitHub."}{" "}
        It refreshes (about 20 s) only when
        the station or source changes, not for each song. Files of a folder or playlist change by themselves, so they
        wait their turn. It covers the header, so nothing else runs with it.
      </p>
    </section>
  );
}
