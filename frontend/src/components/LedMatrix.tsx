import { Grid3x3, RotateCw } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { GpioSummary, LedMatrixState, MatrixLayout } from "../types";
import { Switch } from "./CodecZero";

// What each layout looks like at a loud moment (G green, L lime, A amber,
// R red, P peak, . off), top row first. Matches backend/services/ledmatrix.py.
const PREVIEW: Record<MatrixLayout, string[]> = {
  bars: ["RR.P.", "AA.AA", "LL.LL", "GG.GG", "GG.GG"],
  bands: ["R...P", "AA..A", "LLL.L", "GGGGG", "GGGGG"],
  history: ["...R.", "..AA.", ".LLL.", "GGGGG", "GGGGG"],
  pulse: ["RRRRR", "RAAAR", "RAGAR", "RAAAR", "RRRRR"],
};
const COLOUR: Record<string, string> = {
  G: "#00dc3c",
  L: "#96dc00",
  A: "#ff8c00",
  R: "#ff1400",
  P: "#8c8cb4",
  ".": "rgba(255,255,255,0.06)",
};
const HINT: Record<MatrixLayout, string> = {
  bars: "Left and right as two bars, with a peak dot that holds.",
  bands: "Five frequency bands of the mono mix, bass on the left (80 Hz to 6 kHz), each with a peak dot.",
  history: "The level over the last ~half second, scrolling right to left.",
  pulse: "Rings from the centre; left half follows left, right half right.",
};

function Preview({ layout }: { layout: MatrixLayout }) {
  return (
    <div className="grid grid-cols-5 gap-[2px]" aria-hidden>
      {PREVIEW[layout].join("").split("").map((c, i) => (
        <span key={i} className="h-1.5 w-1.5 rounded-full" style={{ background: COLOUR[c] }} />
      ))}
    </div>
  );
}

/** Settings -> Hardware: the Pimoroni 5x5 RGB matrix as a VU meter. Shown when
 * it answered on the header, or is switched on. `onChanged` reloads the GPIO
 * summary (the Blinkt and FM TX offers depend on it). */
export function LedMatrixHardware({ gpio, onChanged }: { gpio?: GpioSummary; onChanged: () => void }) {
  const [s, setS] = useState<LedMatrixState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [bright, setBright] = useState(40);
  const timer = useRef<ReturnType<typeof setTimeout> | null>(null);
  const live = useRef(true);

  const load = useCallback(
    () =>
      api
        .ledMatrix()
        .then((v) => {
          if (!live.current) return;
          setS(v);
          setBright(Math.round(v.brightness * 100));
        })
        .catch(() => undefined),
    [],
  );
  // Reload whenever the header summary changes (Scan again, FM TX, Blinkt).
  const scanned = gpio?.scanned_at;
  const active = gpio?.active_all?.join(",");
  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [load, scanned, active]);

  const act = async (fn: () => Promise<LedMatrixState>, reload = false) => {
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

  const commitBright = (v: number) => {
    setBright(v);
    if (timer.current) clearTimeout(timer.current);
    timer.current = setTimeout(() => void act(() => api.ledMatrixUpdate({ brightness: v / 100 })), 300);
  };

  if (!s || (!s.enabled && !s.offered && !s.fitted)) return null;

  return (
    <section>
      <h3 className="mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist">
        <Grid3x3 className="h-3.5 w-3.5" /> 5x5 RGB matrix
      </h3>
      <div className="flex items-center justify-between gap-3 py-2 text-sm">
        <div className="min-w-0">
          <p className="font-medium">VU meter on the matrix</p>
          <p className="text-xs text-mist">
            {s.fitted ? `Found at I2C ${s.address}. ` : s.enabled ? "Not answering. " : ""}
            {s.enabled
              ? s.running
                ? "Showing the level."
                : "Starting…"
              : s.refusal || "Switching on turns I2C on now and at every boot."}
          </p>
        </div>
        <Switch
          on={s.enabled}
          busy={busy || (!s.enabled && !s.offered)}
          onClick={() => void act(() => api.ledMatrixPower(!s.enabled), true)}
        />
      </div>
      {(err || s.error) && <p className="pb-2 text-xs text-amber-300">{err || s.error}</p>}
      <div className={`grid grid-cols-2 gap-2 py-2 sm:grid-cols-4 ${s.enabled ? "" : "opacity-40"}`}>
        {s.layouts.map((l) => (
          <button
            key={l.id}
            type="button"
            disabled={busy || !s.enabled}
            onClick={() => void act(() => api.ledMatrixUpdate({ layout: l.id }))}
            title={HINT[l.id]}
            aria-pressed={s.layout === l.id}
            className={`flex flex-col items-center gap-1.5 rounded-xl border px-2 py-2 text-xs ${
              s.layout === l.id ? "border-[var(--accent)] bg-white/10" : "border-white/10"
            }`}
          >
            <Preview layout={l.id} />
            {l.label}
          </button>
        ))}
      </div>
      <div className={`flex items-center gap-3 py-2 ${s.enabled ? "" : "opacity-40"}`}>
        <span className="flex w-16 shrink-0 items-center gap-1 text-xs text-mist">
          <RotateCw className="h-3 w-3" /> Turn
        </span>
        <div className="flex flex-1 gap-1.5" role="radiogroup" aria-label="Matrix rotation">
          {(s.rotations ?? [0, 90, 180, 270]).map((r) => (
            <button
              key={r}
              type="button"
              role="radio"
              aria-checked={s.rotation === r}
              disabled={busy || !s.enabled}
              onClick={() => void act(() => api.ledMatrixUpdate({ rotation: r }))}
              className={`flex-1 rounded-full px-2 py-1 text-xs font-medium ${
                s.rotation === r ? "bg-[var(--accent)] text-ink" : "bg-white/10"
              }`}
            >
              {r}°
            </button>
          ))}
        </div>
      </div>
      <label className={`flex items-center gap-3 py-2 ${s.enabled ? "" : "opacity-40"}`}>
        <span className="w-16 shrink-0 text-xs text-mist">Brightness</span>
        <input
          type="range"
          min={2}
          max={100}
          value={bright}
          disabled={!s.enabled}
          onChange={(e) => commitBright(Number(e.target.value))}
          className="h-1.5 min-w-0 flex-1 cursor-pointer appearance-none rounded-full bg-white/10 accent-[var(--accent)]"
        />
        <span className="w-9 shrink-0 text-right text-xs font-medium">{bright}%</span>
      </label>
      <p className="text-xs text-mist">
        It sits on pins 1-9: 3.3 V, never 5 V. Its draw is held under ~{s.current_cap_ma} mA whatever the
        brightness. Its INT pin takes GPIO 4, so the FM transmitter can't run with it; nor can the Blinkt, a tuner
        or a HAT.
      </p>
    </section>
  );
}

/** The header rules as a short list: which known boards may be on together. */
export function HeaderRules({ gpio }: { gpio?: GpioSummary }) {
  if (!gpio?.rules?.length || !gpio.boards) return null;
  const name = (id: string) => gpio.boards?.find((b) => b.id === id)?.label ?? id;
  const shared = gpio.rules.filter((r) => r.ok);
  return (
    <details className="py-1 text-xs text-mist">
      <summary className="cursor-pointer select-none">Header rules</summary>
      <p className="mt-1">
        Safety first: boards share the header only when they use no common pin (I2C devices at different addresses
        excepted), neither covers the header, and their power fits. A board runs alone until it has been reviewed.
      </p>
      <ul className="mt-1 list-disc pl-4">
        {shared.map((r) => (
          <li key={`${r.a}-${r.b}`}>
            {name(r.a)} + {name(r.b)}: allowed together
          </li>
        ))}
        {gpio.boards
          .filter((b) => b.alone)
          .map((b) => (
            <li key={b.id}>
              {b.label}: {b.covers_header ? "covers the header, " : ""}only on its own
            </li>
          ))}
        <li>Any HAT SAFYDO doesn't know: only on its own</li>
      </ul>
    </details>
  );
}
