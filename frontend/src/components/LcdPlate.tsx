import { MonitorSmartphone } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { GpioSummary, LcdPlateState, LcdSetting } from "../types";
import { Switch } from "./CodecZero";

const FIELDS: { key: LcdSetting; label: string }[] = [
  { key: "backlight", label: "Backlight" },
  { key: "led", label: "LED" },
  { key: "stations", label: "Left / Right" },
  { key: "select_single", label: "Select" },
  { key: "select_double", label: "Select twice" },
  { key: "select_long", label: "Hold Select" },
  { key: "plate", label: "Plate" },
];

function statusLine(s: LcdPlateState): string {
  if (!s.enabled) return s.refusal || "Found. Switching on turns I2C on now and at every boot.";
  if (!s.running) return s.error ? "Trying again every 10 seconds." : "Starting.";
  if (s.display_answers === false) return "The buttons work, but the display didn't answer. Turn the contrast screw if it stays empty.";
  return "Up and Down change the volume, Left and Right the station, track or file.";
}

/** Settings -> Hardware: the 16x2 LCD plate with five buttons and an RGB LED.
 * Shown when it answered on the header, or is switched on. */
export function LcdPlateHardware({ gpio, onChanged }: { gpio?: GpioSummary; onChanged: () => void }) {
  const [s, setS] = useState<LcdPlateState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => api.lcdPlate().then(setS).catch(() => undefined), []);
  const scanned = gpio?.scanned_at;
  const active = gpio?.active_all?.join(",");
  const on = s?.enabled ?? false;
  useEffect(() => {
    void load();
    if (!on) return;
    const t = setInterval(() => {
      if (!document.hidden) void load();
    }, 2000);
    return () => clearInterval(t);
  }, [load, scanned, active, on]);

  const act = async (fn: () => Promise<LcdPlateState>, reload = false) => {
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

  if (!s || (!s.enabled && !s.fitted)) return null;

  return (
    <section>
      <h3 className="mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist">
        <MonitorSmartphone className="h-3.5 w-3.5" /> LCD plate with buttons
      </h3>
      <div className="flex items-center justify-between gap-3 py-2 text-sm">
        <div className="min-w-0">
          <p className="font-medium">Display and buttons</p>
          <p className="text-xs text-mist">{statusLine(s)}</p>
        </div>
        <Switch
          on={s.enabled}
          busy={busy || (!s.enabled && !s.offered)}
          onClick={() => void act(() => api.lcdPlatePower(!s.enabled), true)}
        />
      </div>
      {(err || s.error) && <p className="pb-2 text-xs text-amber-300">{err || s.error}</p>}
      {s.running && (
        <pre
          aria-label="On the display now"
          className="my-2 w-fit rounded-lg border border-white/10 bg-black/40 px-3 py-2 font-mono text-sm leading-relaxed"
        >
          {s.screen.map((line) => line.padEnd(16)).join("\n")}
        </pre>
      )}
      {FIELDS.map(({ key, label }) => (
        <label key={key} className="flex items-center gap-3 py-1 text-xs text-mist">
          <span className="w-24 shrink-0">{label}</span>
          <select
            value={s[key]}
            disabled={busy}
            onChange={(e) => void act(() => api.lcdPlateUpdate({ [key]: e.target.value }))}
            className="min-w-0 flex-1 rounded-lg border border-white/10 bg-ink px-2 py-1 text-white"
          >
            {s.choices[key].map((c) => (
              <option key={c.id} value={c.id}>
                {c.label}
              </option>
            ))}
          </select>
        </label>
      ))}
      <p className="pt-1 text-xs text-mist">
        LED as status: green playing, yellow paused or muted, blue connecting, red recording. Backlight and LED can only be on
        or off, not dimmed. On an Adafruit plate the colours are the backlight itself.
      </p>
    </section>
  );
}
