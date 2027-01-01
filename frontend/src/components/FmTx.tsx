import { RadioTower, TriangleAlert } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import type { FmTxMeters, FmTxSettings, FmTxState } from "../types";

const row = "flex items-center justify-between gap-3 py-2";
const h3 = "mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist";
const select = "rounded-lg bg-black/30 px-2 py-1.5 text-xs disabled:opacity-40";
const input = "w-28 rounded-lg bg-black/30 px-2 py-1.5 text-right text-xs disabled:opacity-40";
const btn = "shrink-0 whitespace-nowrap rounded-full px-3 py-1.5 text-xs font-medium disabled:opacity-40";

const POWER_MA = [2, 4, 6, 8, 10, 12, 14, 16];

function Switch({ on, onClick, busy }: { on: boolean; onClick: () => void; busy?: boolean }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      disabled={busy}
      onClick={onClick}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors disabled:opacity-50 ${
        on ? "bg-[var(--accent)]" : "bg-white/10"
      }`}
    >
      <span className={`absolute top-1 h-4 w-4 rounded-full bg-white transition-transform ${on ? "left-6" : "left-1"}`} />
    </button>
  );
}

/** A text/number field that sends its value on Enter or when it loses focus. */
function Field({
  value,
  onCommit,
  disabled,
  className = input,
  ...rest
}: {
  value: string;
  onCommit: (v: string) => void;
  disabled?: boolean;
  className?: string;
} & Omit<React.InputHTMLAttributes<HTMLInputElement>, "value" | "onChange">) {
  const [draft, setDraft] = useState(value);
  useEffect(() => setDraft(value), [value]);
  const commit = () => {
    if (draft !== value) onCommit(draft);
  };
  return (
    <input
      {...rest}
      value={draft}
      disabled={disabled}
      onChange={(e) => setDraft(e.target.value)}
      onBlur={commit}
      onKeyDown={(e) => e.key === "Enter" && (e.target as HTMLInputElement).blur()}
      className={className}
    />
  );
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}

/** Settings -> Hardware: the switch, with the legal notice the first time. */
export function FmTxHardware({
  s,
  setS,
  onOpenTab,
}: {
  s: FmTxState;
  setS: (s: FmTxState) => void;
  onOpenTab: () => void;
}) {
  const [busy, setBusy] = useState(false);
  const [asking, setAsking] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const power = async (on: boolean, accept = false) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.fmtxPower(on, accept));
      setAsking(false);
      window.dispatchEvent(new Event("safydo:config-changed"));
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  const toggle = () => {
    if (s.on) return void power(false);
    if (!s.settings.notice_accepted_at) return setAsking(true);
    void power(true);
  };

  const blocked = !s.on && (!s.installed || Boolean(s.unavailable) || Boolean(s.refusal));

  return (
    <section>
      <h3 className={h3}>
        <RadioTower className="h-3.5 w-3.5" /> FM transmitter
      </h3>
      <div className={row}>
        <div>
          <p className="font-medium">Transmit on GPIO 4</p>
          <p className="text-xs text-mist">
            {s.on
              ? `On the air at ${s.settings.frequency_mhz.toFixed(2)} MHz, power ${s.settings.power} (${
                  POWER_MA[s.settings.power]
                } mA). ${s.path === "alone" ? "No speaker: the transmitter is the output." : "Alongside the speaker."}`
              : "Pin 7. Only with nothing fitted on the header; the Blinkt goes off while it runs."}
          </p>
        </div>
        <div className="flex items-center gap-2">
          {s.on && (
            <button type="button" onClick={onOpenTab} className={`${btn} bg-white/10`}>
              Settings
            </button>
          )}
          <Switch on={s.on} busy={busy || blocked || asking} onClick={toggle} />
        </div>
      </div>
      {!s.on && (s.unavailable || s.refusal) && (
        <p className="py-1 text-xs text-mist">{s.unavailable || s.refusal}</p>
      )}
      {asking && (
        <div className="mt-1 space-y-2 rounded-xl border border-amber-400/30 bg-amber-400/10 p-3 text-xs">
          <p className="flex items-center gap-1.5 font-medium text-amber-200">
            <TriangleAlert className="h-3.5 w-3.5" /> Before the first transmission
          </p>
          <p className="text-amber-50/90">{s.notice}</p>
          <p className="text-mist">
            It starts at {s.settings.frequency_mhz.toFixed(2)} MHz at the lowest power (2 mA). Wiring and the filter:
            docs/fm-tx.md.
          </p>
          <div className="flex justify-end gap-2">
            <button type="button" disabled={busy} onClick={() => setAsking(false)} className={`${btn} bg-white/10`}>
              Cancel
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void power(true, true)}
              className={`${btn} bg-[var(--accent)] text-white`}
            >
              I understand, switch on
            </button>
          </div>
        </div>
      )}
      {(err || s.error) && <p className="py-1 text-xs text-red-300">{err || s.error}</p>}
    </section>
  );
}

/** One horizontal bar: `frac` 0-1 filled, a peak-hold tick, coloured by zone. */
function Bar({ frac, hold, color, marks = [] }: { frac: number; hold?: number; color: string; marks?: number[] }) {
  const pct = (x: number) => `${Math.max(0, Math.min(1, x)) * 100}%`;
  return (
    <div className="relative h-2.5 min-w-0 flex-1 overflow-hidden rounded-full bg-white/10">
      <div className={`absolute inset-y-0 left-0 rounded-full transition-[width] duration-150 ${color}`} style={{ width: pct(frac) }} />
      {hold != null && hold > 0.01 && <div className="absolute inset-y-0 w-0.5 bg-white" style={{ left: pct(hold) }} />}
      {marks.map((m) => (
        <div key={m} className="absolute inset-y-0 w-px bg-white/40" style={{ left: pct(m) }} />
      ))}
    </div>
  );
}

const DB_FLOOR = -48;
const dbFrac = (db: number) => (Math.max(DB_FLOOR, db) - DB_FLOOR) / -DB_FLOOR;
const levelColor = (db: number) => (db >= -1 ? "bg-red-500" : db >= -6 ? "bg-amber-400" : "bg-emerald-400");

/** Peak with a 1.5 s hold, per bar. */
function useHold(values: number[]): number[] {
  const held = useRef<{ v: number; at: number }[]>([]);
  const now = Date.now();
  return values.map((v, i) => {
    const h = held.current[i];
    if (!h || v >= h.v || now - h.at > 1500) held.current[i] = { v, at: now };
    return held.current[i].v;
  });
}

/** Input (what reaches the transmitter) and output (what it sends), 4 Hz. */
function FmTxMeterPanel() {
  const [m, setM] = useState<FmTxMeters | null>(null);
  const base = useRef<number | null>(null);

  useEffect(() => {
    let live = true;
    const poll = () =>
      void api
        .fmtxMeters()
        .then((next) => live && setM(next))
        .catch(() => {});
    poll();
    const t = window.setInterval(poll, 250);
    return () => {
      live = false;
      window.clearInterval(t);
    };
  }, []);

  const inp = m?.input;
  const out = m?.output;
  const [l, r] = inp?.peak_dbfs ?? [-120, -120];
  const dev = out?.peak_deviation_khz ?? 0;
  const gr = Math.min(out?.limiter_db ?? 0, out?.hf_limiter_db ?? 0); // gain reduction, <= 0
  const [holdL, holdR, holdDev] = useHold([dbFrac(l), dbFrac(r), dev / 90]);
  // Gaps in txengine's input since the tab opened (its counter runs from start).
  if (out?.audio_underruns != null && base.current == null) base.current = out.audio_underruns;
  const gaps = out?.audio_underruns != null && base.current != null ? out.audio_underruns - base.current : 0;

  const label = "w-14 shrink-0 text-[10px] uppercase tracking-wider text-mist";
  const value = "w-20 shrink-0 text-right text-xs tabular-nums";

  return (
    <div className="mt-2 grid gap-x-8 gap-y-3 text-xs lg:grid-cols-2">
      <div className="space-y-1.5">
        <p className="font-medium">Input</p>
        {(["L", "R"] as const).map((ch, i) => {
          const db = i === 0 ? l : r;
          return (
            <div key={ch} className="flex items-center gap-2">
              <span className={label}>{ch}</span>
              <Bar frac={dbFrac(db)} hold={i === 0 ? holdL : holdR} color={levelColor(db)} marks={[dbFrac(-6)]} />
              <span className={value}>{db <= -100 ? "—" : `${db.toFixed(1)} dBFS`}</span>
            </div>
          );
        })}
        <p className="text-mist">
          {inp
            ? `Buffer ${(inp.buffered_ms / 1000).toFixed(1)} s · ${inp.rate / 1000} kHz` +
              (inp.clipped_total ? ` · ${inp.clipped_total} samples at full scale` : "") +
              (inp.dropped_ms ? ` · ${(inp.dropped_ms / 1000).toFixed(1)} s dropped` : "")
            : "No audio reaching the transmitter"}
        </p>
      </div>
      <div className="space-y-1.5">
        <p className="font-medium">Output</p>
        <div className="flex items-center gap-2">
          <span className={label}>Deviation</span>
          <Bar
            frac={dev / 90}
            hold={holdDev}
            color={dev > 75 ? "bg-red-500" : "bg-[var(--accent)]"}
            marks={[75 / 90]}
          />
          <span className={value}>{out ? `±${dev.toFixed(1)} kHz` : "—"}</span>
        </div>
        <div className="flex items-center gap-2">
          <span className={label}>Limiter</span>
          <Bar frac={-gr / 12} color="bg-amber-400" />
          <span className={value}>{out ? `${gr.toFixed(1)} dB` : "—"}</span>
        </div>
        <p className="text-mist">
          {out
            ? `MPX power ${(out.mpx_power_dbr ?? 0) > 0 ? "+" : ""}${(out.mpx_power_dbr ?? 0).toFixed(1)} dBr` +
              ` · crystal ${out.crystal_ppm != null ? `${out.crystal_ppm > 0 ? "+" : ""}${out.crystal_ppm.toFixed(2)} ppm` : "measuring"}` +
              (gaps > 0 ? ` · ${gaps} input gaps` : "")
            : "Waiting for the transmitter"}
        </p>
      </div>
    </div>
  );
}

/** Settings -> FM TX: shown while the transmitter is on. */
export function FmTxTab({ s, setS }: { s: FmTxState; setS: (s: FmTxState) => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [gain, setGain] = useState(s.settings.gain_db);
  const [vol, setVol] = useState(s.settings.volume ?? 100);
  const cfg = s.settings;

  useEffect(() => setGain(s.settings.gain_db), [s.settings.gain_db]);
  useEffect(() => setVol(s.settings.volume ?? 100), [s.settings.volume]);
  const commitVol = () => vol !== (cfg.volume ?? 100) && void update({ volume: vol });

  // Settings and state; the meters poll on their own (FmTxMeterPanel).
  useEffect(() => {
    const t = window.setInterval(() => void api.fmtx().then(setS).catch(() => {}), 2000);
    return () => window.clearInterval(t);
  }, [setS]);

  const update = async (patch: Partial<FmTxSettings>) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.fmtxUpdate(patch));
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  return (
    <>
      <section className="lg:col-span-2">
        <h3 className={h3}>
          <RadioTower className="h-3.5 w-3.5" /> On the air
        </h3>
        <p className="py-1 text-xs text-mist">
          {s.running ? "Transmitting" : "Starting…"} at {cfg.frequency_mhz.toFixed(2)} MHz,{" "}
          {s.path === "alone" ? "as the only output (no speaker connected)" : "with the same sound as the speaker"}.
        </p>
        <label className="flex items-center gap-3 py-2">
          <span className="shrink-0 font-medium">Input volume</span>
          <input
            type="range"
            min={0}
            max={100}
            step={1}
            value={vol}
            disabled={busy}
            onChange={(e) => setVol(Number(e.target.value))}
            onPointerUp={commitVol}
            onKeyUp={commitVol}
            aria-label="FM input volume"
            className="h-1.5 min-w-0 flex-1 cursor-pointer appearance-none rounded-full bg-white/10 accent-[var(--accent)]"
          />
          <span className="w-12 shrink-0 text-right text-xs font-medium tabular-nums">
            {vol === 0 ? "off" : `${vol} %`}
          </span>
        </label>
        <p className="pb-1 text-xs text-mist">
          The FM level. The main volume no longer reaches the transmitter: while it is on, the main slider sets the
          speaker and the wired outputs only. Gain (under Processing) is a fine trim on top.
        </p>
        <FmTxMeterPanel />
      </section>

      <section>
        <h3 className={h3}>Frequency and power</h3>
        <div className={row}>
          <div>
            <p className="font-medium">Frequency</p>
            <p className="text-xs text-mist">87.5-108 MHz. Pick a channel no station uses where you are.</p>
          </div>
          <span className="flex items-center gap-1">
            <Field
              type="number"
              min={87.5}
              max={108}
              step={0.05}
              value={String(cfg.frequency_mhz)}
              disabled={busy}
              onCommit={(v) => void update({ frequency_mhz: Number(v) })}
            />
            <span className="text-xs text-mist">MHz</span>
          </span>
        </div>
        <div className={row}>
          <div>
            <p className="font-medium">Power</p>
            <p className="text-xs text-mist">GPIO drive strength. Keep it at the least.</p>
          </div>
          <select
            value={cfg.power}
            disabled={busy}
            onChange={(e) => void update({ power: Number(e.target.value) })}
            className={select}
          >
            {POWER_MA.map((ma, i) => (
              <option key={i} value={i}>
                {i} · {ma} mA{i === 0 ? " (least)" : ""}
              </option>
            ))}
          </select>
        </div>
        <div className={row}>
          <div>
            <p className="font-medium">Crystal correction</p>
            <p className="text-xs text-mist">Auto measures the board's crystal against network time.</p>
          </div>
          <select
            value={cfg.ppm === "auto" || cfg.ppm === "off" ? cfg.ppm : "auto"}
            disabled={busy}
            onChange={(e) => void update({ ppm: e.target.value })}
            className={select}
          >
            <option value="auto">Auto</option>
            <option value="off">Off</option>
          </select>
        </div>
        <div className={row}>
          <div>
            <p className="font-medium">Start after a reboot</p>
            <p className="text-xs text-mist">Off: a reboot always stops the transmitter.</p>
          </div>
          <Switch on={cfg.on_boot} busy={busy} onClick={() => void update({ on_boot: !cfg.on_boot })} />
        </div>
      </section>

      <section>
        <h3 className={h3}>Modulation</h3>
        <div className={row}>
          <p className="font-medium">Deviation</p>
          <select
            value={cfg.deviation}
            disabled={busy}
            onChange={(e) => void update({ deviation: Number(e.target.value) })}
            className={select}
          >
            <option value={75000}>±75 kHz (broadcast)</option>
            <option value={50000}>±50 kHz</option>
          </select>
        </div>
        <div className={row}>
          <p className="font-medium">Pre-emphasis</p>
          <select
            value={cfg.preemph}
            disabled={busy}
            onChange={(e) => void update({ preemph: e.target.value as FmTxSettings["preemph"] })}
            className={select}
          >
            <option value="eu">50 µs (Europe)</option>
            <option value="us">75 µs (Americas)</option>
            <option value="off">Off</option>
          </select>
        </div>
        <div className={row}>
          <p className="font-medium">Stereo</p>
          <select
            value={cfg.stereo}
            disabled={busy}
            onChange={(e) => void update({ stereo: e.target.value as FmTxSettings["stereo"] })}
            className={select}
          >
            <option value="auto">Auto</option>
            <option value="stereo">Stereo</option>
            <option value="mono">Mono</option>
          </select>
        </div>
        <div className={row}>
          <div>
            <p className="font-medium">Pilot level</p>
            <p className="text-xs text-mist">ITU: 6-7.5 kHz.</p>
          </div>
          <span className="flex items-center gap-1">
            <Field
              type="number"
              min={0}
              max={10000}
              step={250}
              value={String(cfg.pilot)}
              disabled={busy}
              onCommit={(v) => void update({ pilot: Number(v) })}
            />
            <span className="text-xs text-mist">Hz</span>
          </span>
        </div>
        <p className="pt-1 text-xs text-mist">
          Frequency, power and modulation restart the transmitter: half a second of silence.
        </p>
      </section>

      <section>
        <h3 className={h3}>RDS</h3>
        <div className={row}>
          <p className="font-medium">Send RDS</p>
          <Switch on={cfg.rds} busy={busy} onClick={() => void update({ rds: !cfg.rds })} />
        </div>
        <div className={`${row} ${cfg.rds ? "" : "opacity-40"}`}>
          <div>
            <p className="font-medium">Station name</p>
            <p className="text-xs text-mist">8 characters.</p>
          </div>
          <Field
            maxLength={8}
            value={cfg.ps}
            disabled={busy || !cfg.rds}
            onCommit={(v) => void update({ ps: v })}
          />
        </div>
        <div className={`${row} ${cfg.rds ? "" : "opacity-40"}`}>
          <p className="font-medium">RadioText</p>
          <select
            value={cfg.rt_mode}
            disabled={busy || !cfg.rds}
            onChange={(e) => void update({ rt_mode: e.target.value as FmTxSettings["rt_mode"] })}
            className={select}
          >
            <option value="now_playing">What is playing</option>
            <option value="fixed">Fixed text</option>
            <option value="off">None</option>
          </select>
        </div>
        {cfg.rt_mode === "fixed" && (
          <div className={`py-2 ${cfg.rds ? "" : "opacity-40"}`}>
            <Field
              maxLength={64}
              value={cfg.rt}
              disabled={busy || !cfg.rds}
              placeholder="Up to 64 characters"
              onCommit={(v) => void update({ rt: v })}
              className="w-full rounded-lg bg-black/30 px-2 py-1.5 text-xs"
            />
          </div>
        )}
        <div className={`${row} ${cfg.rds ? "" : "opacity-40"}`}>
          <p className="font-medium">Programme type</p>
          <select
            value={cfg.pty}
            disabled={busy || !cfg.rds}
            onChange={(e) => void update({ pty: Number(e.target.value) })}
            className={`${select} max-w-44`}
          >
            {s.pty_names.map((n, i) => (
              <option key={i} value={i}>
                {n}
              </option>
            ))}
          </select>
        </div>
        <div className={`${row} ${cfg.rds ? "" : "opacity-40"}`}>
          <div>
            <p className="font-medium">PI code</p>
            <p className="text-xs text-mist">4 hex digits; receivers group stations by it.</p>
          </div>
          <Field
            maxLength={4}
            value={cfg.pi}
            disabled={busy || !cfg.rds}
            onCommit={(v) => void update({ pi: v.toUpperCase() })}
          />
        </div>
      </section>

      <section>
        <h3 className={h3}>Processing</h3>
        <label className="flex items-center gap-3 py-2">
          <span className="w-16 shrink-0 font-medium">Gain</span>
          <input
            type="range"
            min={-24}
            max={12}
            step={0.5}
            value={gain}
            disabled={busy}
            onChange={(e) => setGain(Number(e.target.value))}
            onPointerUp={() => gain !== cfg.gain_db && void update({ gain_db: gain })}
            onKeyUp={() => gain !== cfg.gain_db && void update({ gain_db: gain })}
            className="h-1.5 min-w-0 flex-1 cursor-pointer appearance-none rounded-full bg-white/10 accent-[var(--accent)]"
          />
          <span className="w-14 shrink-0 text-right text-xs font-medium tabular-nums">
            {gain > 0 ? "+" : ""}
            {gain.toFixed(1)} dB
          </span>
        </label>
        <div className={row}>
          <div>
            <p className="font-medium">Peak limiter</p>
            <p className="text-xs text-mist">Keeps the deviation legal. Off: overload is clipped.</p>
          </div>
          <Switch on={cfg.limiter} busy={busy} onClick={() => void update({ limiter: !cfg.limiter })} />
        </div>
        <div className={row}>
          <div>
            <p className="font-medium">Audio low-pass</p>
            <p className="text-xs text-mist">15 kHz is the FM standard.</p>
          </div>
          <select
            value={cfg.cutoff}
            disabled={busy}
            onChange={(e) => void update({ cutoff: Number(e.target.value) })}
            className={select}
          >
            {[15000, 12000, 10000, 8000, 5000].map((hz) => (
              <option key={hz} value={hz}>
                {hz / 1000} kHz
              </option>
            ))}
          </select>
        </div>
      </section>

      {err && <p className="text-xs text-red-300 lg:col-span-2">{err}</p>}
    </>
  );
}
