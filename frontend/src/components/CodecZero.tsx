import { AudioLines, Cable, CircleDot, Gauge, Lightbulb, Mic, Play, Speaker, Square, TriangleAlert } from "lucide-react";
import { type MutableRefObject, useCallback, useEffect, useRef, useState, memo } from "react";
import { api } from "../api/client";
import { useCollapsed } from "../hooks/useCollapsed";
import { usePoll } from "../hooks/usePoll";
import type { ButtonAction, CodecInput, CodecZeroSettings, CodecZeroState, InputLevel, LineInType } from "../types";
import { CollapseToggle } from "./CollapseToggle";

const row = "flex items-center justify-between gap-3 py-2";
const h3 = "mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist";
const btn = "shrink-0 whitespace-nowrap rounded-full px-3 py-1.5 text-xs font-medium disabled:opacity-40";

type Level = "line_out_db" | "speaker_db" | "line_in_db" | "mic_db";
type Feature = "line_out" | "speaker" | "line_in" | "mic";

const FEATURES: { key: Feature; level: Level; label: string; hint: string; icon: typeof Cable }[] = [
  {
    key: "line_out",
    level: "line_out_db",
    label: "Line out",
    hint: "AUX OUT (pads P2), stereo. Plays next to a connected Bluetooth speaker (Sound Processing).",
    icon: Cable,
  },
  {
    key: "speaker",
    level: "speaker_db",
    label: "Speaker",
    hint: "Onboard mono amplifier, for a small passive speaker. Plays next to Bluetooth too.",
    icon: Speaker,
  },
  {
    key: "line_in",
    level: "line_in_db",
    label: "Line in",
    hint: "AUX IN (pads P1) as a source (phone, mixer, turntable preamp).",
    icon: AudioLines,
  },
  {
    key: "mic",
    level: "mic_db",
    label: "Microphone",
    hint: "Onboard mic as a source.",
    icon: Mic,
  },
];

const INPUT_LABEL: Record<CodecInput, string> = { line_in: "Line in", mic: "Microphone" };

const LINE_IN_TYPES: { id: LineInType; label: string; hint: string }[] = [
  { id: "line", label: "Line", hint: "CD player, DAC, mixer or phono preamp output" },
  { id: "phone", label: "Phone", hint: "A phone's or laptop's headphone output" },
  { id: "phono", label: "Turntable", hint: "Straight from a turntable (magnetic cartridge): adds the RIAA curve" },
];

/** Line / Phone / Turntable: each remembers its own level. */
function LineInTypePicker({
  value,
  busy,
  onPick,
  compact = false,
}: {
  value: LineInType;
  busy: boolean;
  onPick: (t: LineInType) => void;
  /** One row, no hint line (the Live inputs panel; the hint is the tooltip). */
  compact?: boolean;
}) {
  const hint = LINE_IN_TYPES.find((t) => t.id === value)?.hint;
  return (
    <div className={compact ? "" : "pb-1 pl-6"}>
      <div className="flex gap-1.5" role="radiogroup" aria-label="Line in source">
        {LINE_IN_TYPES.map((t) => (
          <button
            key={t.id}
            type="button"
            role="radio"
            aria-checked={value === t.id}
            disabled={busy}
            title={t.hint}
            onClick={() => value !== t.id && onPick(t.id)}
            className={`rounded-full px-3 py-1 text-xs font-medium disabled:opacity-40 ${
              value === t.id ? "bg-[var(--accent)] text-white" : "bg-white/10 text-mist hover:bg-white/15"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>
      {hint && !compact && <p className="pt-1 text-[10px] text-mist">{hint}</p>}
    </div>
  );
}

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}

export function Switch({ on, onClick, busy, label }: { on: boolean; onClick: () => void; busy?: boolean; label?: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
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

/** A dB slider that sends its value once the hand stops moving (250 ms). */
function LevelSlider({
  value,
  range,
  onCommit,
  label = "Level",
  format = (v: number) => `${v > 0 ? "+" : ""}${v} dB`,
}: {
  value: number;
  range: { min: number; max: number; step: number };
  onCommit: (db: number) => void;
  label?: string;
  format?: (v: number) => string;
}) {
  const [draft, setDraft] = useState(value);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => setDraft(value), [value]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  return (
    <label className="flex items-center gap-3 pb-2 pl-6 text-xs text-mist">
      <span className="w-10 shrink-0">{label}</span>
      <input
        type="range"
        min={range.min}
        max={range.max}
        step={range.step}
        value={draft}
        onChange={(e) => {
          const db = Number(e.target.value);
          setDraft(db);
          window.clearTimeout(timer.current);
          timer.current = window.setTimeout(() => onCommit(db), 250);
        }}
        className="flex-1 accent-[var(--accent)]"
      />
      <span className="w-16 shrink-0 text-right font-medium text-white">{format(draft)}</span>
    </label>
  );
}

const PRESSES: { key: "button_single" | "button_double" | "button_long"; label: string }[] = [
  { key: "button_single", label: "Press" },
  { key: "button_double", label: "Double" },
  { key: "button_long", label: "Hold" },
];

const ACTIONS: { id: ButtonAction; label: string }[] = [
  { id: "none", label: "Nothing" },
  { id: "play_pause", label: "Play / pause" },
  { id: "next_station", label: "Next station" },
  { id: "prev_station", label: "Previous station" },
  { id: "next_favorite", label: "Next favourite" },
  { id: "mute", label: "Mute all on / off" },
  { id: "volume_up", label: "Volume up (+5)" },
  { id: "volume_down", label: "Volume down (−5)" },
  { id: "bluetooth", label: "Bluetooth on / off" },
  { id: "together", label: "Bluetooth with wired on / off" },
  { id: "line_out", label: "Line out on / off" },
  { id: "speaker", label: "Speaker on / off" },
  { id: "line_in", label: "Play line in on / off" },
  { id: "mic", label: "Play microphone on / off" },
  { id: "leds", label: "LEDs on / off" },
  { id: "shutdown", label: "Shut down safely" },
];

/** Settings -> Hardware: each Codec Zero feature on its own switch, with its level. */
export function CodecZeroHardware() {
  const [s, setS] = useState<CodecZeroState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  useEffect(() => {
    api.codec().then(setS).catch(() => setS(null));
  }, []);

  const update = async (patch: Partial<CodecZeroSettings>) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.codecUpdate(patch));
      window.dispatchEvent(new Event("safydo:codec-changed"));
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  if (!s?.present) return null;
  const st = s.settings;

  return (
    <section>
      <h3 className={h3}>
        <AudioLines className="h-3.5 w-3.5" /> Codec Zero
      </h3>
      <p className="pb-1 text-xs text-mist">
        {s.output_active
          ? "Playing through the Codec Zero (and a connected Bluetooth speaker). The main volume moves them all; each one's own level, balance and the delay are in Sound Processing."
          : "Every part is off until you switch it on."}
      </p>
      {FEATURES.map(({ key, level, label, hint, icon: Icon }) => (
        <div key={key}>
          <div className={row}>
            <div className="flex items-start gap-2">
              <Icon className="mt-0.5 h-4 w-4 shrink-0 text-mist" />
              <div>
                <p className="font-medium">{label}</p>
                <p className="text-xs text-mist">{hint}</p>
              </div>
            </div>
            <Switch on={st[key]} busy={busy} onClick={() => void update({ [key]: !st[key] })} />
          </div>
          {st[key] && key === "line_in" && (
            <LineInTypePicker value={st.line_in_type} busy={busy} onPick={(t) => void update({ line_in_type: t })} />
          )}
          {st[key] && (
            <LevelSlider
              key={key === "line_in" ? `line_in-${st.line_in_type}` : key}
              value={st[level]}
              range={s.ranges[level]}
              onCommit={(db) => void update({ [level]: db })}
            />
          )}
        </div>
      ))}
      {(st.line_in || st.mic) && (
        <div className="py-2">
          <div className="flex items-start gap-2">
            <Gauge className="mt-0.5 h-4 w-4 shrink-0 text-mist" />
            <div className="min-w-0 flex-1">
              <p className="font-medium">Automatic level (AGC)</p>
              <p className="text-xs text-mist">
                The codec's own level control: it raises a quiet input and lowers a loud one, towards the target. Below
                {" "}-66 dBFS it adds nothing, so hiss and an empty input stay quiet.
              </p>
            </div>
          </div>
          {(["line_in", "mic"] as const)
            .filter((k) => st[k])
            .map((k) => (
              <div key={k} className={row}>
                <p className="pl-6 text-xs">{INPUT_LABEL[k]}</p>
                <Switch
                  on={st[`${k}_agc`]}
                  busy={busy}
                  onClick={() => void update({ [`${k}_agc`]: !st[`${k}_agc`] } as Partial<CodecZeroSettings>)}
                />
              </div>
            ))}
          {((st.line_in && st.line_in_agc) || (st.mic && st.mic_agc)) && (
            <>
              <LevelSlider
                label="Target"
                value={st.agc_target_db}
                range={s.ranges.agc_target_db}
                format={(v) => `${v} dBFS`}
                onCommit={(v) => void update({ agc_target_db: v })}
              />
              <LevelSlider
                label="Max gain"
                value={st.agc_max_gain_db}
                range={s.ranges.agc_max_gain_db}
                format={(v) => `±${v} dB`}
                onCommit={(v) => void update({ agc_max_gain_db: v })}
              />
            </>
          )}
        </div>
      )}
      {(st.line_out || st.speaker) && (
        <div className={row}>
          <div className="flex items-start gap-2">
            <Lightbulb className="mt-0.5 h-4 w-4 shrink-0 text-mist" />
            <div>
              <p className="font-medium">Status LEDs</p>
              <p className="text-xs text-mist">
                Green while the line out is on, red while the speaker is on. Brighter with the volume; a faint glow
                when muted.
                {s.leds?.error ? ` · ${s.leds.error}` : ""}
              </p>
            </div>
          </div>
          <Switch on={st.leds} busy={busy} onClick={() => void update({ leds: !st.leds })} />
        </div>
      )}
      {(st.line_out || st.speaker) && st.leds && (
        <LevelSlider
          label="Max"
          value={st.led_brightness}
          range={{ min: 5, max: 100, step: 5 }}
          format={(v) => `${v} %`}
          onCommit={(v) => void update({ led_brightness: v })}
        />
      )}
      <div className="py-2">
        <div className="flex items-start gap-2">
          <CircleDot className="mt-0.5 h-4 w-4 shrink-0 text-mist" />
          <div className="min-w-0 flex-1">
            <p className="font-medium">Button</p>
            <p className="text-xs text-mist">
              The button on the board. Double press: two presses within a third of a second. Long: hold it for about a
              second.
              {s.leds && !s.leds.button ? " · not readable now" : ""}
              {s.leds?.last_press ? ` · last: ${s.leds.last_press.replace("_", " ")}` : ""}
            </p>
            <div className="mt-2 space-y-1.5">
              {PRESSES.map(({ key, label }) => (
                <label key={key} className="flex items-center gap-3 text-xs text-mist">
                  <span className="w-14 shrink-0">{label}</span>
                  <select
                    value={st[key]}
                    disabled={busy}
                    onChange={(e) => void update({ [key]: e.target.value as ButtonAction })}
                    className="min-w-0 flex-1 rounded-lg border border-white/10 bg-ink px-2 py-1 text-white"
                  >
                    {ACTIONS.map(({ id, label: name }) => (
                      <option key={id} value={id}>
                        {name}
                      </option>
                    ))}
                  </select>
                </label>
              ))}
            </div>
          </div>
        </div>
      </div>
      {st.mic && (st.speaker || st.line_out) && (
        <p className="flex items-start gap-1.5 py-1 text-xs text-amber-200">
          <TriangleAlert className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          Playing the microphone through a speaker near it can howl: keep them apart, or lower the level.
        </p>
      )}
      {(err || s.error) && <p className="py-1 text-xs text-red-300">{err || s.error}</p>}
    </section>
  );
}

/** Main page: play the Codec Zero's inputs. Shown only while one is switched on. */
function CodecInputsPanelImpl({
  onChange,
  levelRef,
}: {
  onChange: () => void;
  levelRef: MutableRefObject<InputLevel | null>;
}) {
  const [s, setS] = useState<CodecZeroState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [collapsed, toggleCollapsed] = useCollapsed("codec-inputs");

  const load = useCallback(() => api.codec().then(setS).catch(() => undefined), []);

  useEffect(() => {
    void load();
    window.addEventListener("safydo:codec-changed", load);
    return () => window.removeEventListener("safydo:codec-changed", load);
  }, [load]);
  // Another source ends a live input, so keep the state fresh while shown.
  // Not on a box without a Codec Zero, nor while collapsed or in a hidden tab.
  usePoll(load, 3000, !collapsed && s?.present !== false);

  const run = async (fn: () => Promise<CodecZeroState>) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await fn());
      onChange();
    } catch (e) {
      setErr(errText(e));
    } finally {
      setBusy(false);
    }
  };

  if (!s?.present) return null;
  const inputs = (["line_in", "mic"] as CodecInput[]).filter((k) => s.settings[k]);
  if (!inputs.length) return null;

  return (
    <section className="glass rounded-2xl p-4" data-collapsed={collapsed}>
      <div className="mb-3 flex items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 font-display text-lg font-semibold">
          <AudioLines className="h-4 w-4 text-[var(--accent)]" /> Live inputs
        </h2>
        <div className="flex items-center gap-2">
          {s.listening && (
            <span className="flex items-center gap-1.5 text-xs text-mist">
              <span className="h-2 w-2 animate-pulse rounded-full bg-red-400" /> {INPUT_LABEL[s.listening]}
            </span>
          )}
          <CollapseToggle collapsed={collapsed} onToggle={toggleCollapsed} label="Live inputs" />
        </div>
      </div>
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap gap-2">
          {inputs.map((k) => {
            const on = s.listening === k;
            const Icon = k === "mic" ? Mic : AudioLines;
            return (
              <button
                key={k}
                type="button"
                disabled={busy}
                onClick={() => void run(() => (on ? api.codecStop() : api.codecPlay(k)))}
                className={`${btn} flex items-center gap-1.5 ${on ? "bg-[var(--accent)] text-white" : "bg-white/10"}`}
              >
                <Icon className="h-3.5 w-3.5" />
                {INPUT_LABEL[k]}
                {on ? <Square className="h-3 w-3" /> : <Play className="h-3 w-3" />}
              </button>
            );
          })}
        </div>
        {s.settings.line_in && (
          <LineInTypePicker
            compact
            value={s.settings.line_in_type}
            busy={busy}
            onPick={(t) => void run(() => api.codecUpdate({ line_in_type: t }))}
          />
        )}
      </div>
      {s.listening === "line_in" && (
        <div className="-mb-2 mt-3 -ml-6">
          <LevelSlider
            key={`live-${s.settings.line_in_type}`}
            value={s.settings.line_in_db}
            range={s.ranges.line_in_db}
            onCommit={(db) => void run(() => api.codecUpdate({ line_in_db: db }))}
          />
        </div>
      )}
      {s.listening && (
        <InputMeter
          which={s.listening}
          levelRef={levelRef}
          agc={s.settings[`${s.listening}_agc`]}
          target={s.settings.agc_target_db}
          busy={busy}
          onToggleAgc={() =>
            void run(() =>
              api.codecUpdate({ [`${s.listening}_agc`]: !s.settings[`${s.listening!}_agc`] } as Partial<CodecZeroSettings>),
            )
          }
        />
      )}
      {(err || s.error) && <p className="pt-2 text-xs text-red-300">{err || s.error}</p>}
    </section>
  );
}

// Meter scale: -60..0 dBFS. Below -60 a live input is as good as silent.
const METER_FLOOR = -60;
const SILENT_DB = -60;

function pct(db: number): number {
  return Math.max(0, Math.min(100, ((db - METER_FLOOR) / -METER_FLOOR) * 100));
}

function barColour(db: number): string {
  if (db >= -3) return "bg-red-500";
  if (db >= -12) return "bg-amber-400";
  return "bg-emerald-400";
}

/**
 * The live input's level as the codec records it (before mpv, before the
 * volume): stereo bars for line in, one bar for the mic (a mono capsule).
 * Peak with a short hold, RMS as the solid part, a clip lamp, and a plain
 * "no signal" when nothing arrives, which is the point: is there sound?
 */
function InputMeter({
  which,
  levelRef,
  agc,
  target,
  busy,
  onToggleAgc,
}: {
  which: CodecInput;
  levelRef: MutableRefObject<InputLevel | null>;
  agc: boolean;
  target: number;
  busy: boolean;
  onToggleAgc: () => void;
}) {
  const stereo = which === "line_in";
  const [view, setView] = useState({ peak: [METER_FLOOR, METER_FLOOR], rms: [METER_FLOOR, METER_FLOOR], clip: false, stale: true });
  const hold = useRef({ peak: [METER_FLOOR, METER_FLOOR], clipUntil: 0, quietSince: 0 });
  const [silent, setSilent] = useState(false);

  useEffect(() => {
    // 12 Hz is enough for the eye; the WS brings 20 Hz into the ref.
    const id = window.setInterval(() => {
      const lv = levelRef.current;
      const now = Date.now();
      const h = hold.current;
      if (!lv || lv.input !== which || lv.stale || !lv.peak || !lv.rms) {
        h.peak = h.peak.map((p) => Math.max(METER_FLOOR, p - 3));
        setView({ peak: h.peak, rms: [METER_FLOOR, METER_FLOOR], clip: false, stale: true });
        return;
      }
      let peak = lv.peak as number[];
      let rms = lv.rms as number[];
      if (!stereo) {
        peak = [Math.max(peak[0], peak[1])];
        rms = [Math.max(rms[0], rms[1])];
      }
      // Peak falls back at 12 dB/s; a new higher one takes over at once.
      h.peak = peak.map((p, i) => Math.max(p, (h.peak[i] ?? METER_FLOOR) - 1));
      if (lv.clip) h.clipUntil = now + 1500;
      const loud = Math.max(...peak);
      if (loud > SILENT_DB) h.quietSince = 0;
      else if (!h.quietSince) h.quietSince = now;
      setSilent(h.quietSince > 0 && now - h.quietSince > 2000);
      setView({ peak: h.peak, rms, clip: now < h.clipUntil, stale: false });
    }, 80);
    return () => window.clearInterval(id);
  }, [levelRef, which, stereo]);

  const labels = stereo ? ["L", "R"] : ["Mic"];
  return (
    <div className="mt-3 space-y-1.5">
      {labels.map((label, i) => {
        const p = view.peak[i] ?? METER_FLOOR;
        const r = view.rms[i] ?? METER_FLOOR;
        return (
          <div key={label} className="flex items-center gap-2 text-[10px] text-mist">
            <span className="w-6 shrink-0 text-right">{label}</span>
            <div className="relative h-2.5 flex-1 overflow-hidden rounded-full bg-white/10" aria-label={`${label} level`}>
              <div className={`absolute inset-y-0 left-0 opacity-40 ${barColour(p)}`} style={{ width: `${pct(p)}%` }} />
              <div className={`absolute inset-y-0 left-0 ${barColour(r)}`} style={{ width: `${pct(r)}%` }} />
              {agc && <div className="absolute inset-y-0 w-px bg-white/70" style={{ left: `${pct(target)}%` }} title="AGC target" />}
            </div>
            <span className="w-12 shrink-0 tabular-nums">{view.stale || p <= METER_FLOOR ? "—" : `${p.toFixed(0)} dB`}</span>
          </div>
        );
      })}
      <div className="flex items-center justify-between gap-2 pt-1 text-[10px]">
        <span className={view.clip ? "font-semibold text-red-400" : silent || view.stale ? "text-amber-300" : "text-emerald-300"}>
          {view.clip
            ? "Clipping: lower the level"
            : view.stale
              ? "Waiting for the input…"
              : silent
                ? "No signal: is anything plugged in and playing?"
                : "Signal"}
        </span>
        <button
          type="button"
          disabled={busy}
          onClick={onToggleAgc}
          title="Automatic level: the codec raises a quiet input and lowers a loud one"
          className={`flex items-center gap-1 rounded-full px-2.5 py-1 font-medium disabled:opacity-40 ${
            agc ? "bg-[var(--accent)] text-white" : "bg-white/10 text-mist"
          }`}
        >
          <Gauge className="h-3 w-3" /> AGC {agc ? "on" : "off"}
        </button>
      </div>
    </div>
  );
}

// Memoised: the App re-renders every second with the status; this panel's
// props do not change with it, so it need not re-render with it.
export const CodecInputsPanel = memo(CodecInputsPanelImpl);
