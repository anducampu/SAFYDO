import { Bluetooth, Cable, Monitor, Speaker, Timer, Usb } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePoll } from "../hooks/usePoll";
import { api } from "../api/client";
import type { OutputsPatch, OutputsState, SpeakerChannel } from "../types";

const POLL_MS = 3000;
// A slider the hand just moved keeps its own value this long, so a status
// read in flight never yanks it back.
const HOLD_MS = 1500;

function errText(e: unknown): string {
  return e instanceof Error ? e.message : "Something went wrong";
}

function panLabel(p: number): string {
  if (p === 0) return "Centre";
  return p < 0 ? `L ${-p}` : `R ${p}`;
}

/** A slider that sends once the hand stops (250 ms) and double-click resets. */
function Slider({
  label,
  value,
  min,
  max,
  step = 1,
  format,
  onCommit,
  resetTo,
  disabled,
  buttons,
}: {
  label: string;
  value: number;
  min: number;
  max: number;
  step?: number;
  format: (v: number) => string;
  onCommit: (v: number) => void;
  resetTo?: number;
  disabled?: boolean;
  /** - and + for one step: finer than a finger on the slider. */
  buttons?: boolean;
}) {
  const [draft, setDraft] = useState(value);
  const touched = useRef(0);
  const timer = useRef<number | undefined>(undefined);
  useEffect(() => {
    if (Date.now() - touched.current > HOLD_MS) setDraft(value);
  }, [value]);
  useEffect(() => () => window.clearTimeout(timer.current), []);
  const send = (v: number) => {
    touched.current = Date.now();
    setDraft(v);
    window.clearTimeout(timer.current);
    timer.current = window.setTimeout(() => onCommit(v), 250);
  };
  const nudge = (by: number, sign: string) =>
    buttons && (
      <button
        type="button"
        disabled={disabled || (by < 0 ? draft <= min : draft >= max)}
        onClick={() => send(Math.max(min, Math.min(max, draft + by)))}
        className="h-7 w-7 shrink-0 rounded-lg bg-white/5 text-sm leading-none text-mist transition-colors hover:bg-white/10 disabled:opacity-40"
        aria-label={`${label} ${by > 0 ? "+" : "-"}${step}`}
      >
        {sign}
      </button>
    );
  // Not a <label> around it all: a click on the text would press the first button.
  return (
    <div className="flex items-center gap-2 text-xs">
      <span className="w-14 shrink-0 text-mist">{label}</span>
      {nudge(-step, "−")}
      <input
        type="range"
        min={min}
        max={max}
        step={step}
        value={draft}
        disabled={disabled}
        onChange={(e) => send(Number(e.target.value))}
        onDoubleClick={() => resetTo !== undefined && send(resetTo)}
        className="h-1.5 min-w-0 flex-1 cursor-pointer appearance-none rounded-full bg-white/10 accent-[var(--accent)] disabled:opacity-40"
        aria-label={label}
        title={resetTo !== undefined ? "Double-click to reset" : undefined}
      />
      {nudge(step, "+")}
      <span className={`${buttons ? "w-12" : "w-16"} shrink-0 text-right font-medium`}>{format(draft)}</span>
    </div>
  );
}

const DELAY_STEP = 5;

/** The delay of a wired output. Below `floor` the box can't go, so the slider
 * starts there ("min", stored as 0). */
function DelaySlider({ label, value, floor, max, onCommit }: {
  label: string;
  value: number;
  floor: number;
  max: number;
  onCommit: (v: number) => void;
}) {
  const min = Math.ceil(floor / DELAY_STEP) * DELAY_STEP;
  return (
    <Slider
      label={label}
      value={Math.max(min, value)}
      min={min}
      max={max}
      step={DELAY_STEP}
      format={(v) => (v <= min ? "min" : `${v} ms`)}
      resetTo={min}
      onCommit={(v) => onCommit(v <= min ? 0 : v)}
      buttons
    />
  );
}

function OutputRow({
  icon: Icon,
  title,
  note,
  live,
  children,
}: {
  icon: typeof Cable;
  title: string;
  note?: string;
  live: boolean;
  children: React.ReactNode;
}) {
  return (
    <div className={`rounded-xl bg-white/[0.03] p-3 ${live ? "" : "opacity-60"}`}>
      <div className="mb-2 flex items-center gap-2">
        <Icon className="h-3.5 w-3.5 shrink-0 text-mist" />
        <p className="min-w-0 truncate text-xs font-medium">{title}</p>
        {note && <span className="ml-auto shrink-0 text-[10px] text-mist">{note}</span>}
      </div>
      <div className="space-y-2">{children}</div>
    </div>
  );
}

const db = (v: number) => `${v > 0 ? "+" : ""}${v} dB`;
const CHANNELS: { id: SpeakerChannel; label: string }[] = [
  { id: "left", label: "Left" },
  { id: "mix", label: "L + R" },
  { id: "right", label: "Right" },
];

/** Sound Processing -> Outputs: each output's level and balance, and the delay
 * that keeps the wired outputs in step with the Bluetooth speaker. */
export function OutputsSection({ active = true }: { active?: boolean }) {
  const [s, setS] = useState<OutputsState | null>(null);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(
    () =>
      api
        .outputs()
        .then(setS)
        .catch(() => setS(null)),
    [],
  );

  useEffect(() => {
    void load();
    window.addEventListener("safydo:codec-changed", load);
    return () => window.removeEventListener("safydo:codec-changed", load);
  }, [load]);
  // Slowly while there is nothing to show (no speaker, no wired output); not
  // at all while Sound Processing is collapsed or the tab is hidden.
  const shown = Boolean(s && (s.bluetooth.connected || (s.line_out.present && (s.line_out.on || s.speaker.on)) || s.usb.playing || s.hdmi?.playing));
  usePoll(load, shown ? POLL_MS : 15000, active);

  const [testing, setTesting] = useState(false);
  const channelTest = async () => {
    setErr(null);
    setTesting(true);
    try {
      await api.outputsTest();
      await new Promise((r) => window.setTimeout(r, 4500));
    } catch (e) {
      setErr(errText(e));
    } finally {
      setTesting(false);
    }
  };

  const update = async (patch: OutputsPatch) => {
    setErr(null);
    try {
      setS(await api.outputsUpdate(patch));
    } catch (e) {
      setErr(errText(e));
    }
  };

  if (!s) return null;
  const bt = s.bluetooth;
  const wiredPresent = s.line_out.present;
  const codecOn = wiredPresent && (s.line_out.on || s.speaker.on);
  const cardOn = codecOn || s.usb.playing;
  const hdmiOn = Boolean(s.hdmi?.playing);
  const wiredOn = cardOn || hdmiOn;
  // Two sorts of wired output need lining up without a speaker too.
  const delays = bt.connected && wiredOn ? s.together && s.together_possible : cardOn && hdmiOn;
  const floor = s.tap?.floor_ms ?? 0;
  const several = s.mode === "together";
  if (!bt.connected && !wiredOn) return null;
  const testRow = (
    <div className="flex items-center gap-2 text-xs">
      <button
        type="button"
        disabled={testing}
        onClick={() => void channelTest()}
        className="rounded-lg bg-white/5 px-2.5 py-1 text-mist transition-colors hover:bg-white/10 disabled:opacity-50"
      >
        {testing ? "Testing…" : "Test L / R"}
      </button>
      <span className="text-[10px] text-mist">
        A low tone on the left, then a higher one on the right. Each should come from one speaker only.
      </span>
    </div>
  );

  return (
    <div className="mt-3 space-y-2">
      <p className="font-display text-[10px] uppercase tracking-[0.2em] text-mist">Outputs</p>

      {bt.connected && (
        <OutputRow
          icon={Bluetooth}
          title={bt.name || "Bluetooth speaker"}
          live={bt.playing}
          note={bt.playing ? undefined : "silent: wired output alone"}
        >
          {/* Alone, the main volume already is the speaker's own volume. */}
          {several && bt.volume !== null && bt.remote_volume !== false && (
            <Slider
              label="Volume"
              value={bt.volume}
              min={0}
              max={100}
              format={(v) => `${v} %`}
              onCommit={(v) => void update({ bt_volume: v })}
            />
          )}
          <Slider
            label="Pan"
            value={bt.pan}
            min={-100}
            max={100}
            format={panLabel}
            resetTo={0}
            onCommit={(v) => void update({ bt_pan: v })}
          />
        </OutputRow>
      )}

      {s.usb.playing && (
        <OutputRow icon={Usb} title={s.usb.name || "USB sound card"} live={s.mode !== "bluetooth"}>
          {s.usb.range ? (
            <Slider
              label="Level"
              value={s.usb.db}
              min={s.usb.range.min}
              max={s.usb.range.max}
              step={s.usb.range.step}
              format={db}
              onCommit={(v) => void update({ usb_db: v })}
            />
          ) : (
            <p className="text-[10px] text-mist">
              This card has no volume control of its own. The main volume still sets its level.
            </p>
          )}
          {s.usb.can_pan && (
            <Slider
              label="Pan"
              value={s.usb.pan}
              min={-100}
              max={100}
              format={panLabel}
              resetTo={0}
              onCommit={(v) => void update({ usb_pan: v })}
            />
          )}
          {testRow}
        </OutputRow>
      )}

      {s.hdmi?.playing && (
        <OutputRow icon={Monitor} title={`${s.hdmi.name || "Screen"} (HDMI)`} live={s.mode !== "bluetooth"}>
          <Slider
            label="Level"
            value={s.hdmi.db}
            min={s.hdmi.range.min}
            max={s.hdmi.range.max}
            step={s.hdmi.range.step}
            format={db}
            resetTo={0}
            onCommit={(v) => void update({ hdmi_db: v })}
          />
          {testRow}
        </OutputRow>
      )}

      {wiredPresent && s.line_out.on && (
        <OutputRow icon={Cable} title="Line out" live={s.mode !== "bluetooth"}>
          <Slider
            label="Level"
            value={s.line_out.db}
            min={s.line_out.range.min}
            max={s.line_out.range.max}
            step={s.line_out.range.step}
            format={db}
            onCommit={(v) => void update({ line_out_db: v })}
          />
          <Slider
            label="Pan"
            value={s.line_out.pan}
            min={-100}
            max={100}
            format={panLabel}
            resetTo={0}
            onCommit={(v) => void update({ line_out_pan: v })}
          />
          {testRow}
        </OutputRow>
      )}

      {wiredPresent && s.speaker.on && (
        <OutputRow icon={Speaker} title="Speaker (mono)" live={s.mode !== "bluetooth"}>
          <Slider
            label="Level"
            value={s.speaker.db}
            min={s.speaker.range.min}
            max={s.speaker.range.max}
            step={s.speaker.range.step}
            format={db}
            onCommit={(v) => void update({ speaker_db: v })}
          />
          <div className="flex items-center gap-2 text-xs">
            <span className="w-14 shrink-0 text-mist">Plays</span>
            <div className="flex gap-1">
              {CHANNELS.map(({ id, label }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() =>
                    void update(s.line_out.on ? { speaker_channel_line_out: id } : { speaker_channel: id })
                  }
                  className={`rounded-lg px-2.5 py-1 transition-colors ${
                    s.speaker.channel_effective === id
                      ? "bg-[var(--accent)] text-white"
                      : "bg-white/5 text-mist hover:bg-white/10"
                  }`}
                >
                  {label}
                </button>
              ))}
            </div>
          </div>
          {s.line_out.on && (
            <p className="text-[10px] text-mist">
              {s.speaker.channel_effective === "right"
                ? "Line out stays stereo. The codec feeds this speaker from its right channel, so L + R or Left make the line out mono too."
                : "The line out is mono now: it shares the speaker's channels. Right puts it back to stereo."}
            </p>
          )}
        </OutputRow>
      )}

      {((bt.connected && wiredOn) || delays) && (
        <div className="space-y-2 rounded-xl bg-white/[0.03] p-3">
          {bt.connected ? (
            <label className="flex items-center justify-between gap-2 text-xs">
              <span>Bluetooth and wired together</span>
              <button
                type="button"
                role="switch"
                aria-checked={s.together}
                onClick={() => void update({ together: !s.together })}
                className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${
                  s.together ? "bg-[var(--accent)]" : "bg-white/10"
                }`}
              >
                <span
                  className={`absolute top-1 h-4 w-4 rounded-full bg-white transition-transform ${
                    s.together ? "left-6" : "left-1"
                  }`}
                />
              </button>
            </label>
          ) : (
            <p className="text-xs">Wired and HDMI together</p>
          )}
          {bt.connected && !s.together_possible && (
            <p className="text-[10px] text-amber-200">
              Needs the cmt LADSPA plugins (install.sh installs them); until then the wired outputs play alone.
            </p>
          )}
          {delays && (
            <>
              <div className="flex items-center gap-2">
                <Timer className="h-3.5 w-3.5 shrink-0 text-mist" />
                <div className="min-w-0 flex-1 space-y-2">
                  {cardOn && (
                    <DelaySlider
                      label="Wired"
                      value={s.wired_delay_ms}
                      floor={floor}
                      max={s.delay_range.max}
                      onCommit={(v) => void update({ wired_delay_ms: v })}
                    />
                  )}
                  {hdmiOn && (
                    <DelaySlider
                      label="HDMI"
                      value={s.hdmi_delay_ms ?? 0}
                      floor={floor}
                      max={s.delay_range.max}
                      onCommit={(v) => void update({ hdmi_delay_ms: v })}
                    />
                  )}
                  {bt.connected && (
                    <Slider
                      label="Bluetooth"
                      value={s.bt_delay_ms}
                      min={s.bt_delay_range.min}
                      max={s.bt_delay_range.max}
                      step={DELAY_STEP}
                      format={(v) => `${v} ms`}
                      resetTo={0}
                      onCommit={(v) => void update({ bt_delay_ms: v })}
                      buttons
                    />
                  )}
                </div>
              </div>
              <p className="text-[10px] text-mist">
                Raise the one you hear first until they match; the one you hear last stays at its lowest
                {floor ? ` (min = ${floor} ms here)` : ""}.
                {hdmiOn ? " Screens usually sound late." : ""}
                {bt.connected ? " A new Bluetooth delay makes a short gap." : ""}
                {s.tap?.underruns ? ` · ${s.tap.underruns} gaps on the wired side` : ""}
              </p>
            </>
          )}
        </div>
      )}

      {(err || s.error) && <p className="text-xs text-red-300">{err || s.error}</p>}
    </div>
  );
}
