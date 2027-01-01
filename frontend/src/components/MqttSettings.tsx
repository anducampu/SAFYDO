import { ChevronDown, Eye, EyeOff, Loader2, RefreshCw, ShieldAlert, Upload } from "lucide-react";
import { useEffect, useMemo, useRef, useState } from "react";
import { api } from "../api/client";
import type { MqttGroup, MqttSettings, MqttUpdate } from "../types";

const inputCls =
  "min-w-0 w-full rounded-lg border border-white/10 bg-black/20 px-3 py-1.5 text-xs outline-none focus:border-[var(--accent)] disabled:opacity-50";
const h3 = "mb-1 font-display text-xs uppercase tracking-[0.2em] text-mist";

type Draft = Omit<MqttUpdate, "password" | "clear_password">;
const EDITABLE: (keyof Draft)[] = [
  "host", "port", "transport", "ws_path", "security", "tls_version", "protocol", "username",
  "client_id", "base_topic", "qos", "retain", "keepalive", "format", "state_topics",
  "status_interval", "commands", "alerts", "ha_discovery", "ha_prefix",
];

function pick(s: MqttSettings): Draft {
  const d: Record<string, unknown> = {};
  for (const k of EDITABLE) d[k] = k === "commands" ? { ...s.commands } : s[k];
  return d as Draft;
}

function Toggle({ on, onClick, label }: { on: boolean; onClick: () => void; label: string }) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={on}
      aria-label={label}
      onClick={onClick}
      className={`relative h-6 w-11 shrink-0 rounded-full transition-colors ${on ? "bg-[var(--accent)]" : "bg-white/10"}`}
    >
      <span className={`absolute top-1 h-4 w-4 rounded-full bg-white transition-transform ${on ? "left-6" : "left-1"}`} />
    </button>
  );
}

function Field({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="block space-y-1 py-1">
      <span className="text-xs font-medium">{label}</span>
      {children}
      {hint && <span className="block text-[10px] text-mist">{hint}</span>}
    </label>
  );
}

/** What a command looks like in the chosen format, for the reference below. */
function example(fmt: string, name: string, arg: string): string {
  if (!arg) return fmt === "json" ? `{"cmd":"${name}"}` : name;
  const lit = (v: string) => (/^-?\d+(\.\d+)?$|^(true|false)$/.test(v) ? v : JSON.stringify(v));
  const pairs = arg.split(" ").map((t) => /^([a-z_]+)=(.*)$/.exec(t));
  const isKv = pairs.every(Boolean);
  if (fmt === "json") {
    const body = isKv
      ? pairs.map((m) => `"${m![1]}":${lit(m![2])}`).join(",")
      : `"value":${lit(arg)}`;
    return `{"cmd":"${name}",${body}}`;
  }
  if (fmt === "csv") return isKv ? `${name},${arg.split(" ").join(",")}` : `${name},${arg}`;
  return `${name} ${arg}`;
}

const SAMPLE: Record<string, string> = {
  play_stream: "Radio ZU", volume: "40", mute: "toggle", seek: "90", radio_tune: "93.5",
  bt_power: "on", eq: "on", eq_preset: "flat", record: "on", get: "streams", bt_codec: "AAC",
  api: "method=GET path=/api/eq", outputs: "bt_pan=-20", codec: "line_out=true", radio_play: "93.5", radio_seek: "up",
  play_url: "https://example.com/live.mp3", volume_up: "5", volume_down: "5", fmtx: "off",
  bt_connect: "AA:BB:CC:DD:EE:FF", bt_primary: "AA:BB:CC:DD:EE:FF", line_in: "on", mic: "off",
  volume_follow: "off", radio_mono: "on", play_playlist: "Party", play_file: "/media/usb/song.flac",
};

/**
 * Settings → MQTT. Shown while MQTT control is on (General). Everything a
 * broker needs: address, TCP or WebSockets, plain / TLS / TLS without
 * verification, CA and client certificate, login, topics, format, and which
 * command groups this box accepts.
 */
export function MqttTab({ row }: { row: string }) {
  const [s, setS] = useState<MqttSettings | null>(null);
  const [d, setD] = useState<Draft | null>(null);
  const [password, setPassword] = useState("");
  const [showPw, setShowPw] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [refOpen, setRefOpen] = useState(false);
  const loaded = useRef(false);

  // Status every 3 s while the tab is open; the form keeps the user's edits.
  useEffect(() => {
    let alive = true;
    const load = () =>
      api
        .mqtt()
        .then((next) => {
          if (!alive) return;
          setS(next);
          if (!loaded.current) {
            loaded.current = true;
            setD(pick(next));
          }
        })
        .catch((e) => alive && setMsg({ text: e instanceof Error ? e.message : "Unavailable", error: true }));
    void load();
    const t = window.setInterval(load, 3000);
    return () => {
      alive = false;
      window.clearInterval(t);
    };
  }, []);

  const dirty = useMemo(() => {
    if (!s || !d) return false;
    return password !== "" || JSON.stringify(d) !== JSON.stringify(pick(s));
  }, [s, d, password]);

  if (!s || !d) {
    return <p className="text-xs text-mist">{msg?.text ?? "Loading…"}</p>;
  }

  const set = <K extends keyof Draft>(k: K, v: Draft[K]) => setD({ ...d, [k]: v });
  const tls = d.security !== "none";

  const setSecurity = (v: Draft["security"]) => {
    // Move the port along with the usual defaults, only when it is one of them.
    let port = d.port;
    if (d.transport === "tcp") {
      if (v !== "none" && port === 1883) port = 8883;
      if (v === "none" && port === 8883) port = 1883;
    }
    setD({ ...d, security: v, port });
  };

  const save = async (extra: MqttUpdate = {}) => {
    setBusy(true);
    setMsg(null);
    try {
      const next = await api.setMqtt({ ...d, ...(password ? { password } : {}), ...extra });
      setS(next);
      setD(pick(next));
      setPassword("");
      setMsg({ text: "Saved. Connecting with the new settings…" });
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Saving failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  const upload = async (kind: "ca" | "cert" | "key", file: File | null) => {
    setMsg(null);
    try {
      const next = await api.setMqttTls(kind, file ? await file.text() : null);
      setS(next);
      setMsg({ text: file ? `${file.name} saved` : "Removed" });
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Upload failed", error: true });
    }
  };

  const reconnect = async () => {
    setBusy(true);
    try {
      setS(await api.mqttReconnect());
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  const st = s.status;
  const dot =
    st.state === "connected" ? "bg-emerald-400" : st.state === "connecting" ? "bg-amber-400 animate-pulse" : st.state === "error" ? "bg-red-500" : "bg-white/30";
  const base = d.base_topic || s.effective_base_topic;
  const groups = Object.keys(s.groups) as MqttGroup[];

  return (
    <>
      <section className="lg:col-span-2">
        <h3 className={h3}>Connection</h3>
        <div className={row}>
          <div className="min-w-0">
            <p className="flex items-center gap-2 font-medium">
              <span className={`inline-block h-2.5 w-2.5 rounded-full ${dot}`} />
              {st.state === "connected" ? "Connected" : st.state === "connecting" ? "Connecting" : st.state === "error" ? "Not connected" : "Off"}
            </p>
            <p className="break-words text-xs text-mist">
              {st.detail || "—"}
              {st.state === "connected" &&
                ` · ${st.received} received · ${st.published} published${st.refused ? ` · ${st.refused} refused` : ""}`}
            </p>
            {st.last_command && (
              <p className={`text-[10px] ${st.last_command.ok ? "text-mist" : "text-red-300"}`}>
                Last command: {st.last_command.cmd} → {st.last_command.ok ? "ok" : st.last_command.detail}
              </p>
            )}
            {!s.paho && <p className="text-[10px] text-red-300">python3-paho-mqtt is missing: run install.sh.</p>}
          </div>
          <button
            type="button"
            onClick={() => void reconnect()}
            disabled={busy}
            className="flex shrink-0 items-center gap-1.5 rounded-full bg-white/5 px-3 py-1.5 text-xs text-mist hover:text-white disabled:opacity-50"
          >
            <RefreshCw className="h-3.5 w-3.5" /> Reconnect
          </button>
        </div>
      </section>

      <section>
        <h3 className={h3}>Broker</h3>
        <div className="grid grid-cols-[1fr_6rem] gap-2">
          <Field label="Server" hint="Name or IP, e.g. 10.0.0.5 or broker.example.com">
            <input className={inputCls} value={d.host} placeholder="broker.local" onChange={(e) => set("host", e.target.value)} />
          </Field>
          <Field label="Port">
            <input
              className={inputCls}
              type="number"
              min={1}
              max={65535}
              value={d.port}
              onChange={(e) => set("port", Number(e.target.value) || 0)}
            />
          </Field>
        </div>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Transport">
            <select className={inputCls} value={d.transport} onChange={(e) => set("transport", e.target.value as Draft["transport"])}>
              <option value="tcp">TCP (mqtt / mqtts)</option>
              <option value="websockets">WebSockets (ws / wss)</option>
            </select>
          </Field>
          <Field label="Protocol">
            <select className={inputCls} value={d.protocol} onChange={(e) => set("protocol", e.target.value as Draft["protocol"])}>
              <option value="3.1.1">MQTT 3.1.1</option>
              <option value="5">MQTT 5</option>
              <option value="3.1">MQTT 3.1</option>
            </select>
          </Field>
        </div>
        {d.transport === "websockets" && (
          <Field label="WebSocket path">
            <input className={inputCls} value={d.ws_path} onChange={(e) => set("ws_path", e.target.value)} />
          </Field>
        )}
        <div className="grid grid-cols-2 gap-2">
          <Field label="Client id" hint={`Empty: ${s.effective_client_id}`}>
            <input className={inputCls} value={d.client_id} placeholder={s.effective_client_id} onChange={(e) => set("client_id", e.target.value)} />
          </Field>
          <Field label="Keepalive (s)">
            <input className={inputCls} type="number" min={5} max={3600} value={d.keepalive} onChange={(e) => set("keepalive", Number(e.target.value) || 0)} />
          </Field>
        </div>
      </section>

      <section>
        <h3 className={h3}>Security</h3>
        <Field label="Encryption">
          <select className={inputCls} value={d.security} onChange={(e) => setSecurity(e.target.value as Draft["security"])}>
            <option value="none">None (plain MQTT)</option>
            <option value="tls">TLS/SSL, certificate verified (secure)</option>
            <option value="tls_insecure">TLS/SSL, certificate not verified</option>
          </select>
        </Field>
        {d.security === "tls_insecure" && (
          <p className="flex gap-1.5 text-[10px] text-amber-300">
            <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
            Encrypted, but anyone in the path can pretend to be the broker. Prefer uploading the broker's CA below.
          </p>
        )}
        {tls && (
          <>
            <Field label="TLS version">
              <select className={inputCls} value={d.tls_version} onChange={(e) => set("tls_version", e.target.value as Draft["tls_version"])}>
                <option value="auto">1.2 or newer</option>
                <option value="1.3">1.3 only</option>
                <option value="1.2">1.2 only</option>
              </select>
            </Field>
            {(
              [
                ["ca", "CA certificate", "For a private or self-signed broker. Empty: the system's trusted CAs."],
                ["cert", "Client certificate", "Only for brokers that ask for one (mutual TLS)."],
                ["key", "Client key", "Unencrypted PEM key that goes with the client certificate."],
              ] as const
            ).map(([kind, label, hint]) => (
              <div key={kind} className={row}>
                <div className="min-w-0">
                  <p className="text-xs font-medium">{label}</p>
                  <p className="text-[10px] text-mist">{s.tls_files[kind] ? "Saved" : hint}</p>
                </div>
                <div className="flex shrink-0 gap-1.5">
                  <label className="flex cursor-pointer items-center gap-1 rounded-full bg-white/5 px-2.5 py-1 text-xs text-mist hover:text-white">
                    <Upload className="h-3 w-3" /> {s.tls_files[kind] ? "Replace" : "Upload"}
                    <input
                      type="file"
                      accept=".pem,.crt,.cer,.key,text/plain"
                      className="hidden"
                      onChange={(e) => {
                        void upload(kind, e.target.files?.[0] ?? null);
                        e.target.value = "";
                      }}
                    />
                  </label>
                  {s.tls_files[kind] && (
                    <button type="button" onClick={() => void upload(kind, null)} className="rounded-full bg-white/5 px-2.5 py-1 text-xs text-mist hover:text-white">
                      Remove
                    </button>
                  )}
                </div>
              </div>
            ))}
          </>
        )}
        <div className="grid grid-cols-2 gap-2">
          <Field label="User name">
            <input className={inputCls} value={d.username} autoComplete="off" onChange={(e) => set("username", e.target.value)} />
          </Field>
          <Field label="Password" hint={s.password_set ? "Saved. Type to change." : undefined}>
            <div className="flex gap-1">
              <input
                className={inputCls}
                type={showPw ? "text" : "password"}
                value={password}
                autoComplete="new-password"
                placeholder={s.password_set ? "••••••••" : ""}
                onChange={(e) => setPassword(e.target.value)}
              />
              <button type="button" aria-label={showPw ? "Hide" : "Show"} onClick={() => setShowPw(!showPw)} className="px-1 text-mist hover:text-white">
                {showPw ? <EyeOff className="h-3.5 w-3.5" /> : <Eye className="h-3.5 w-3.5" />}
              </button>
            </div>
          </Field>
        </div>
        {s.password_set && (
          <button type="button" onClick={() => void save({ clear_password: true })} className="text-[10px] text-mist underline hover:text-white">
            Remove the saved password
          </button>
        )}
      </section>

      <section>
        <h3 className={h3}>Topics and format</h3>
        <Field label="Base topic" hint={`Empty: ${s.effective_base_topic}`}>
          <input className={inputCls} value={d.base_topic} placeholder={s.effective_base_topic} onChange={(e) => set("base_topic", e.target.value)} />
        </Field>
        <div className="grid grid-cols-2 gap-2">
          <Field label="Format" hint="What SAFYDO publishes. Commands are read in any of the three.">
            <select className={inputCls} value={d.format} onChange={(e) => set("format", e.target.value as Draft["format"])}>
              <option value="json">JSON</option>
              <option value="text">Text (key=value)</option>
              <option value="csv">CSV</option>
            </select>
          </Field>
          <Field label="QoS">
            <select className={inputCls} value={d.qos} onChange={(e) => set("qos", Number(e.target.value) as Draft["qos"])}>
              <option value={0}>0 · at most once</option>
              <option value={1}>1 · at least once</option>
              <option value={2}>2 · exactly once</option>
            </select>
          </Field>
        </div>
        <Field label="Full status at least every (s)" hint="Changes go out at once; this is the heartbeat.">
          <input className={inputCls} type="number" min={5} max={3600} value={d.status_interval} onChange={(e) => set("status_interval", Number(e.target.value) || 0)} />
        </Field>
        <div className={row}>
          <div>
            <p className="text-xs font-medium">Retain state</p>
            <p className="text-[10px] text-mist">A dashboard sees the current state as soon as it subscribes.</p>
          </div>
          <Toggle on={!!d.retain} label="Retain state" onClick={() => set("retain", !d.retain)} />
        </div>
        <div className={row}>
          <div>
            <p className="text-xs font-medium">One topic per value</p>
            <p className="text-[10px] text-mist">{base}/state/volume, …/state/title… Plain values, easy for Home Assistant or Node-RED.</p>
          </div>
          <Toggle on={!!d.state_topics} label="One topic per value" onClick={() => set("state_topics", !d.state_topics)} />
        </div>
        <div className={row}>
          <div>
            <p className="text-xs font-medium">Warnings</p>
            <p className="text-[10px] text-mist">
              Processor, temperature, memory or main drive over the limit (Settings → System): {base}/alert, …/state/health, …/state/alerts.
            </p>
          </div>
          <Toggle on={!!d.alerts} label="Warnings" onClick={() => set("alerts", !d.alerts)} />
        </div>
        <div className={row}>
          <div>
            <p className="text-xs font-medium">Home Assistant discovery</p>
            <p className="text-[10px] text-mist">
              SAFYDO shows up in Home Assistant by itself, as a device with its state, volume, switches and buttons
              (only for the command groups allowed below). Switching it off removes them from Home Assistant.
            </p>
          </div>
          <Toggle on={!!d.ha_discovery} label="Home Assistant discovery" onClick={() => set("ha_discovery", !d.ha_discovery)} />
        </div>
        {d.ha_discovery && (
          <Field label="Discovery prefix" hint="Home Assistant's default is homeassistant.">
            <input className={inputCls} value={d.ha_prefix ?? ""} onChange={(e) => set("ha_prefix", e.target.value)} />
          </Field>
        )}
      </section>

      <section>
        <h3 className={h3}>Commands accepted</h3>
        {groups.map((g) => (
          <div key={g} className={row}>
            <div className="min-w-0">
              <p className="text-xs font-medium capitalize">{g}</p>
              <p className={`text-[10px] ${g === "system" || g === "api" ? "text-amber-300" : "text-mist"}`}>{s.groups[g]}</p>
            </div>
            <Toggle
              on={!!d.commands?.[g]}
              label={g}
              onClick={() => set("commands", { ...(d.commands as Record<MqttGroup, boolean>), [g]: !d.commands?.[g] })}
            />
          </div>
        ))}
        <p className="text-[10px] text-mist">
          Anyone who can publish on the broker can do what is switched on here. Give SAFYDO its own broker user and
          an ACL on {base}/#.
        </p>
      </section>

      <section className="lg:col-span-2">
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => void save()}
            disabled={busy || !dirty}
            className="flex items-center gap-1.5 rounded-full bg-[var(--accent)] px-4 py-1.5 text-xs font-medium text-white disabled:opacity-40"
          >
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />} Save and connect
          </button>
          {dirty && (
            <button
              type="button"
              onClick={() => {
                setD(pick(s));
                setPassword("");
              }}
              className="rounded-full bg-white/5 px-3 py-1.5 text-xs text-mist hover:text-white"
            >
              Undo changes
            </button>
          )}
          {msg && <span className={`text-xs ${msg.error ? "text-red-300" : "text-mist"}`}>{msg.text}</span>}
        </div>
      </section>

      <section className="lg:col-span-2">
        <button type="button" onClick={() => setRefOpen(!refOpen)} className={`${h3} flex items-center gap-1`}>
          <ChevronDown className={`h-3.5 w-3.5 transition-transform ${refOpen ? "" : "-rotate-90"}`} /> Topics and commands
        </button>
        {refOpen && (
          <div className="space-y-3 text-xs">
            <table className="w-full text-left">
              <tbody className="[&_td]:py-0.5 [&_td]:pr-3 [&_td]:align-top">
                <tr><td className="font-mono">{base}/cmd</td><td className="text-mist">send a command, e.g. <span className="font-mono">{example(d.format ?? "json", "volume", "40")}</span></td></tr>
                <tr><td className="font-mono">{base}/cmd/&lt;name&gt;</td><td className="text-mist">the payload is the argument: <span className="font-mono">cmd/volume ← 40</span></td></tr>
                <tr><td className="font-mono">{base}/result</td><td className="text-mist">reply to each command (ok, detail, your "id")</td></tr>
                <tr><td className="font-mono">{base}/status</td><td className="text-mist">full state, in the format above</td></tr>
                <tr><td className="font-mono">{base}/state/&lt;field&gt;</td><td className="text-mist">state, source, station, title, volume, muted, eq, bt_connected, bt_codec, radio_frequency_khz, recording…</td></tr>
                <tr><td className="font-mono">{base}/data/&lt;what&gt;</td><td className="text-mist">answer to get (streams, favorites, bt_devices…)</td></tr>
                <tr><td className="font-mono">{base}/availability</td><td className="text-mist">online / offline (last will)</td></tr>
                <tr><td className="font-mono">{base}/info</td><td className="text-mist">commands this box accepts</td></tr>
              </tbody>
            </table>
            <p className="text-[10px] text-mist">
              Retained messages on the command topics are ignored, so nothing replays after a reconnect.
            </p>
            <table className="w-full text-left">
              <thead className="text-[10px] uppercase tracking-wider text-mist">
                <tr><th className="pr-3">Command</th><th className="pr-3">Example</th><th>What it does</th></tr>
              </thead>
              <tbody className="[&_td]:py-0.5 [&_td]:pr-3 [&_td]:align-top">
                {s.catalogue.map((c) => (
                  <tr key={c.name} className={d.commands?.[c.group] ? "" : "opacity-40"}>
                    <td className="font-mono">{c.name}</td>
                    <td className="font-mono text-mist">{example(d.format ?? "json", c.name, c.args ? SAMPLE[c.name] ?? c.args.replace(/[[\]]/g, "").split(/[ |]/)[0] : "")}</td>
                    <td className="text-mist">{c.help}{c.args ? ` (${c.args})` : ""}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
      </section>
    </>
  );
}
