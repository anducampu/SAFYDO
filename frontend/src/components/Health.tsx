import { Cpu, HardDrive, HeartPulse, Loader2, MemoryStick, Thermometer } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { usePoll } from "../hooks/usePoll";
import type { HealthAlert, HealthResponse, HealthSettings, UsageRow } from "../types";
import { bytes } from "./RecordingsPanel";
import type { SettingsTab } from "./SettingsModal";

const ICONS = { cpu: Cpu, temperature: Thermometer, ram: MemoryStick, disk: HardDrive };

const reading = (a: HealthAlert) => `${a.unit === "GB" ? a.value.toFixed(1) : Math.round(a.value)} ${a.unit}`;

/** What uses the most, the busiest (or the largest) first. */
function UsageList({ rows, by, max, onOpen }: {
  rows: UsageRow[];
  by: "cpu" | "memory";
  max?: number;
  onOpen: (tab: SettingsTab) => void;
}) {
  // What can be acted on: the system itself is no advice in the short list.
  const list = rows.filter((r) => !max || r.id !== "system").sort((a, b) => b[by] - a[by]);
  return (
    <ul className="space-y-2">
      {list.slice(0, max).map((r) => (
        <li key={r.id} className="text-xs">
          <div className="flex items-baseline justify-between gap-3">
            <span className="min-w-0 font-medium">
              {r.name}
              {r.tab && (
                <button
                  type="button"
                  onClick={() => onOpen(r.tab as SettingsTab)}
                  className="ml-2 font-normal text-[var(--accent)] underline-offset-2 hover:underline"
                  aria-label={`Settings for ${r.name}`}
                >
                  Settings
                </button>
              )}
            </span>
            <span className="shrink-0 tabular-nums text-mist">
              {r.cpu.toFixed(1)} % · {bytes(r.memory)}
            </span>
          </div>
          {r.hint && <p className="text-[11px] text-mist">{r.hint}</p>}
        </li>
      ))}
    </ul>
  );
}

/**
 * Header, left of Live: one icon per warning, none while all is well. Pointing
 * at one (or a tap) says what is wrong and which features use the most. That is
 * measured only then, so the warning doesn't add to the load.
 */
export function HealthIcons({ alerts, onOpen }: { alerts?: HealthAlert[]; onOpen: (tab?: SettingsTab) => void }) {
  const [shown, setShown] = useState<HealthAlert["id"] | null>(null);
  const [data, setData] = useState<HealthResponse | null>(null);
  const [failed, setFailed] = useState(false);
  const timer = useRef<number | undefined>(undefined);
  const box = useRef<HTMLDivElement>(null);
  const alert = alerts?.find((a) => a.id === shown);
  const open = Boolean(alert);

  useEffect(() => {
    if (!open) return;
    let gone = false;
    setFailed(false);
    api
      .systemHealth(true)
      .then((d) => !gone && setData(d))
      .catch(() => !gone && setFailed(true));
    const away = (e: Event) => {
      if (e instanceof KeyboardEvent ? e.key === "Escape" : !box.current?.contains(e.target as Node)) setShown(null);
    };
    document.addEventListener("pointerdown", away);
    document.addEventListener("keydown", away);
    return () => {
      gone = true;
      document.removeEventListener("pointerdown", away);
      document.removeEventListener("keydown", away);
    };
  }, [open]);
  useEffect(() => () => window.clearTimeout(timer.current), []);

  if (!alerts?.length) return null;
  const show = (id: HealthAlert["id"]) => {
    window.clearTimeout(timer.current);
    setShown(id);
  };
  const go = (tab: SettingsTab) => {
    setShown(null);
    onOpen(tab);
  };
  return (
    <div
      ref={box}
      className="flex items-center gap-1"
      onPointerEnter={() => window.clearTimeout(timer.current)}
      // Time to move from the icon to the card.
      onPointerLeave={(e) => {
        if (e.pointerType === "mouse") timer.current = window.setTimeout(() => setShown(null), 300);
      }}
    >
      {alerts.map((a) => {
        const Icon = ICONS[a.id];
        return (
          <button
            key={a.id}
            type="button"
            onPointerEnter={(e) => e.pointerType === "mouse" && show(a.id)}
            onClick={() => show(a.id)}
            aria-expanded={shown === a.id}
            aria-label={`${a.name} ${a.level === "critical" ? "very high" : "warning"}: ${reading(a)}`}
            className={`rounded-full p-2 transition-colors ${
              a.level === "critical" ? "bg-red-500/20 text-red-300 hover:bg-red-500/30" : "bg-amber-400/15 text-amber-300 hover:bg-amber-400/25"
            }`}
          >
            <Icon className="h-3.5 w-3.5" />
          </button>
        );
      })}
      {alert && (
        <div
          role="dialog"
          aria-label={`${alert.name} warning`}
          className="absolute right-0 top-full z-50 mt-2 w-80 max-w-full rounded-2xl border border-white/10 bg-[#14161f] p-4 text-left shadow-2xl"
        >
          <p className="flex items-baseline justify-between gap-3 text-sm font-semibold">
            {alert.name}
            <span className={`tabular-nums ${alert.level === "critical" ? "text-red-300" : "text-amber-300"}`}>{reading(alert)}</span>
          </p>
          <p className="mt-1 text-xs text-mist">{alert.text}</p>
          <div className="mt-3">
            {alert.id === "disk" ? (
              <p className="text-xs">
                {data?.recordings_bytes != null && `Recordings there take ${bytes(data.recordings_bytes)}. `}
                Delete the ones you don't need, or{" "}
                <button type="button" onClick={() => go("recording")} className="text-[var(--accent)] hover:underline">
                  save new ones to a USB drive
                </button>
                .
              </p>
            ) : data?.usage ? (
              <>
                <p className="mb-2 text-[11px] uppercase tracking-wider text-mist">Uses the most now</p>
                <UsageList rows={data.usage} by={alert.id === "ram" ? "memory" : "cpu"} max={4} onOpen={go} />
              </>
            ) : failed ? (
              <p className="text-xs text-mist">What uses the most could not be measured.</p>
            ) : (
              <p className="flex items-center gap-2 text-xs text-mist">
                <Loader2 className="h-3.5 w-3.5 animate-spin" /> Looking at what uses the most…
              </p>
            )}
          </div>
          <button type="button" onClick={() => go("system")} className="mt-3 text-xs text-[var(--accent)] hover:underline">
            All features and warning limits
          </button>
        </div>
      )}
    </div>
  );
}

const LIMITS: { key: Exclude<keyof HealthSettings, "enabled">; label: string; options: number[]; what: string }[] = [
  { key: "cpu_percent", label: "Processor above", options: [50, 60, 75, 85], what: "average of a minute" },
  { key: "temperature_c", label: "Temperature above", options: [60, 65, 70, 75], what: "the Pi slows down at 80 °C" },
  { key: "ram_percent", label: "Memory above", options: [70, 80, 85, 90], what: "in use" },
  { key: "disk_free_gb", label: "Main drive below", options: [1, 2, 5, 10, 20], what: "free" },
];

/** Settings → System: what uses the most, and when to warn. */
export function HealthSettingsCard({ onOpen, mqtt }: { onOpen: (tab: SettingsTab) => void; mqtt: boolean }) {
  const [data, setData] = useState<HealthResponse | null>(null);
  const [mqttOn, setMqttOn] = useState<boolean | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const load = useCallback(async () => setData(await api.systemHealth(true)), []);
  useEffect(() => {
    load().catch((e) => setError(e instanceof Error ? e.message : "Unavailable"));
  }, [load]);
  usePoll(load, 10000);
  useEffect(() => {
    if (mqtt) api.mqtt().then((m) => setMqttOn(m.alerts)).catch(() => setMqttOn(null));
  }, [mqtt]);

  const run = async (job: () => Promise<void>) => {
    setBusy(true);
    setError(null);
    try {
      await job();
    } catch (e) {
      setError(e instanceof Error ? e.message : "That didn't work");
    } finally {
      setBusy(false);
    }
  };
  const save = (patch: Partial<HealthSettings>) =>
    void run(async () => {
      const d = await api.setSystemHealth(patch);
      setData((old) => ({ ...old, ...d }));
    });

  const h3 = "mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist";
  const row = "flex items-center justify-between gap-3 py-1.5";
  const s = data?.settings;
  const toggle = (on: boolean, label: string, onClick: () => void) => (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      disabled={busy}
      onClick={onClick}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors disabled:opacity-50 ${on ? "bg-[var(--accent)]" : "bg-white/10"}`}
    >
      <span className={`absolute top-1 h-4 w-4 rounded-full bg-white transition-transform ${on ? "left-6" : "left-1"}`} />
    </button>
  );
  return (
    <>
      <section>
        <h3 className={h3}>
          <Cpu className="h-3.5 w-3.5" /> What uses the most
        </h3>
        <p className="mb-2 text-xs text-mist">
          Share of the whole processor, and memory, right now. If the board struggles, switch off what you don't need, from the top down.
        </p>
        {data?.usage ? <UsageList rows={data.usage} by="cpu" onOpen={onOpen} /> : !error && <p className="text-xs text-mist">Measuring…</p>}
      </section>
      <section>
        <h3 className={h3}>
          <HeartPulse className="h-3.5 w-3.5" /> Warnings
        </h3>
        {s && data && (
          <>
            <div className={row}>
              <p className="text-xs text-mist">An icon beside Live when a limit is passed. Yellow at your limit, red where trouble starts.</p>
              {toggle(s.enabled, "Warnings", () => save({ enabled: !s.enabled }))}
            </div>
            {s.enabled &&
              LIMITS.map(({ key, label, options, what }) => {
                const lim = data.limits[key];
                return (
                  <div key={key} className={row}>
                    <div>
                      <p className="text-sm">{label}</p>
                      <p className="text-[11px] text-mist">
                        {what} · red at {lim.critical} {lim.unit}
                      </p>
                    </div>
                    <select
                      value={s[key]}
                      disabled={busy}
                      aria-label={label}
                      onChange={(e) => save({ [key]: Number(e.target.value) })}
                      className="rounded-lg bg-black/30 px-2 py-1.5 text-xs"
                    >
                      {[...new Set([...options, s[key]])]
                        .sort((a, b) => a - b)
                        .map((v) => (
                          <option key={v} value={v}>
                            {v} {lim.unit}
                            {v === lim.default ? " (default)" : ""}
                          </option>
                        ))}
                    </select>
                  </div>
                );
              })}
            {s.enabled && mqtt && mqttOn !== null && (
              <div className={row}>
                <p className="text-sm">Send warnings over MQTT</p>
                {toggle(mqttOn, "Send warnings over MQTT", () =>
                  void run(async () => setMqttOn((await api.setMqtt({ alerts: !mqttOn })).alerts))
                )}
              </div>
            )}
          </>
        )}
        {error && <p className="text-xs text-red-300">{error}</p>}
      </section>
    </>
  );
}
