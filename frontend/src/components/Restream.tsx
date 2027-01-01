import { Cast, Check, Copy, Loader2 } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { usePoll } from "../hooks/usePoll";
import type { PlayerStatus, RestreamSettings, RestreamState, RestreamStateId } from "../types";
import { Switch } from "./CodecZero";

const STATES: Record<RestreamStateId, string> = {
  off: "Off",
  starting: "Starting…",
  connecting: "Connecting to the server…",
  waiting: "Waiting for something to play",
  silence: "Nothing plays: sending silence",
  paused: "Paused",
  sending: "Sending",
};
const input =
  "w-full min-w-0 rounded-lg border border-white/10 bg-ink px-3 py-1.5 text-sm text-white outline-none focus:border-[var(--accent)] disabled:opacity-50";
const h3 = "mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist";

/** Header: the stream goes out, and how many listen. */
export function RestreamIcon({ restream, onOpen }: { restream: PlayerStatus["restream"]; onOpen: () => void }) {
  if (!restream) return null;
  const n = restream.listeners;
  const text = `Stream out: ${STATES[restream.state]}${restream.sending ? `, ${restream.sending}` : ""}${n != null ? `, ${n} listening` : ""}`;
  return (
    <button
      type="button"
      onClick={onOpen}
      title={text}
      aria-label={text}
      className={`flex items-center gap-1 rounded-full bg-white/5 px-2.5 py-1.5 text-[11px] font-medium tabular-nums transition-colors hover:bg-white/10 ${
        restream.state === "connecting" ? "text-amber-300" : "text-[var(--accent)]"
      }`}
    >
      <Cast className="h-3.5 w-3.5" />
      {n != null && n > 0 && n}
    </button>
  );
}

function Row({ label, hint, children }: { label: string; hint?: string; children: React.ReactNode }) {
  return (
    <label className="grid grid-cols-[minmax(0,1fr)_minmax(0,1.2fr)] items-center gap-3 py-1.5 text-sm">
      <span className="min-w-0">
        {label}
        {hint && <span className="block text-xs text-mist">{hint}</span>}
      </span>
      {children}
    </label>
  );
}

const RATES = [16, 24, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224, 256, 320];

/** Settings → Stream out: what plays, sent to an Icecast server or to players on the network. */
export function RestreamTab() {
  const [s, setS] = useState<RestreamState | null>(null);
  const [d, setD] = useState<RestreamSettings | null>(null);
  const [password, setPassword] = useState("");
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);
  const [loadErr, setLoadErr] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);
  const live = useRef(true);

  const load = useCallback(
    () =>
      api
        .restream()
        .then((v) => {
          if (!live.current) return;
          setS(v);
          setLoadErr(null);
          setD((old) => old ?? v.settings);
        })
        .catch((e) => live.current && setLoadErr(e instanceof Error ? e.message : "Unavailable")),
    [],
  );
  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [load]);
  usePoll(load, 2000);

  if (!s || !d) return <p className="text-xs text-mist">{loadErr ?? "Loading…"}</p>;

  const set = (patch: Partial<RestreamSettings>) => setD({ ...d, ...patch });
  const on = s.settings.enabled;
  const same = JSON.stringify({ ...d, enabled: on }) === JSON.stringify(s.settings) && !password;
  const auto = d.format === "auto";
  const codec = s.formats.find((f) => f.id === (auto ? d.encode_format : d.format));
  const pickCodec = (key: "format" | "encode_format", id: string) => {
    const f = s.formats.find((x) => x.id === (key === "format" && id === "auto" ? d.encode_format : id));
    set({ [key]: id, ...(f?.max ? { bitrate: d.bitrate >= f.min && d.bitrate <= f.max ? d.bitrate : f.usual } : {}) });
  };
  const save = async (enabled: boolean) => {
    setBusy(true);
    setErr(null);
    try {
      const next = await api.restreamUpdate({ ...d, enabled, ...(password ? { password } : {}) });
      setS(next);
      setD(next.settings);
      setPassword("");
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };
  // Only the switch: a half-typed address must not keep the stream going out.
  const switchOff = async () => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.restreamUpdate({ enabled: false }));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(s.url);
    } catch {
      // Without https the clipboard is closed: select and copy the old way.
      const t = document.createElement("textarea");
      t.value = s.url;
      document.body.appendChild(t);
      t.select();
      document.execCommand("copy");
      t.remove();
    }
    setCopied(true);
    window.setTimeout(() => setCopied(false), 1500);
  };
  const codecs = s.formats.map((f) => (
    <option key={f.id} value={f.id}>
      {f.name}
    </option>
  ));

  return (
    <>
      <section>
        <div className="flex items-center justify-between gap-3">
          <h3 className={h3}>
            <Cast className="h-3.5 w-3.5" /> Stream out
          </h3>
          <Switch on={on} busy={busy} label="Stream out" onClick={() => void (on ? switchOff() : save(true))} />
        </div>
        <p className="text-xs text-mist">
          Sends whatever plays (stations, FM, files, links, live inputs) to other players or to an Icecast server. Your volume and mute don't
          change it; pause does.
        </p>
        {on && (
          <div className="mt-2 rounded-xl bg-black/20 p-3 text-sm">
            <p className="font-medium">
              {STATES[s.state]}
              {s.sending && (
                <span className="font-normal text-mist">
                  {" "}
                  · {s.sending}
                  {s.original ? ", the original" : ""}
                </span>
              )}
              {s.listeners != null && (
                <span className="font-normal text-mist">
                  {" "}
                  · {s.listeners} listening
                </span>
              )}
            </p>
            {s.url && (
              <div className="mt-1 flex items-center gap-2">
                <a href={s.url} target="_blank" rel="noreferrer" className="min-w-0 truncate text-xs text-[var(--accent)] hover:underline">
                  {s.url}
                </a>
                <button type="button" onClick={() => void copy()} aria-label="Copy the address" className="shrink-0 rounded-lg p-1.5 text-mist hover:text-white">
                  {copied ? <Check className="h-3.5 w-3.5" /> : <Copy className="h-3.5 w-3.5" />}
                </button>
              </div>
            )}
            {s.error && <p className="mt-1 text-xs text-red-300">{s.error}</p>}
          </div>
        )}
        <div className="mt-2">
          <Row label="Codec">
            <select value={d.format} onChange={(e) => pickCodec("format", e.target.value)} className={input}>
              <option value="auto">Auto: the original</option>
              {codecs}
            </select>
          </Row>
          {auto && (
            <>
              <p className="pb-1 text-xs text-mist">
                Sends a station, link or file as it is, without encoding again. When you change to one in another codec, listeners are
                disconnected and have to connect again; some players do that by themselves. Pick a fixed codec to keep everyone connected.
              </p>
              <Row label="Without an original" hint="FM, live inputs, WAV">
                <select value={d.encode_format} onChange={(e) => pickCodec("encode_format", e.target.value)} className={input}>
                  {codecs}
                </select>
              </Row>
            </>
          )}
          {codec && codec.max > 0 && (
            <Row label="Bitrate">
              <select value={d.bitrate} onChange={(e) => set({ bitrate: Number(e.target.value) })} className={input}>
                {[...new Set([...RATES.filter((r) => r >= codec.min && r <= codec.max), d.bitrate])]
                  .sort((a, b) => a - b)
                  .map((r) => (
                    <option key={r} value={r}>
                      {r} kbps
                    </option>
                  ))}
              </select>
            </Row>
          )}
          <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
            <div className="min-w-0">
              <p>Equalizer for listeners too</p>
              <p className="text-xs text-mist">{auto ? "Not on an original, which is sent as it is" : "Otherwise they hear it without"}</p>
            </div>
            <Switch on={d.eq} label="Equalizer for listeners too" onClick={() => set({ eq: !d.eq })} />
          </div>
        </div>
      </section>

      <section>
        <h3 className={h3}>Where to</h3>
        <Row label="Send to">
          <select value={d.server} onChange={(e) => set({ server: e.target.value as RestreamSettings["server"] })} className={input}>
            <option value="direct">Players on the network</option>
            <option value="internal" disabled={!s.icecast}>
              Icecast on this box{s.icecast ? "" : " (not installed)"}
            </option>
            <option value="external">Another Icecast server</option>
          </select>
        </Row>
        {d.server === "external" ? (
          <>
            <Row label="Server">
              <input value={d.host} onChange={(e) => set({ host: e.target.value })} placeholder="icecast.example.com" className={input} />
            </Row>
            <Row label="Port">
              <input type="number" value={d.host_port} onChange={(e) => set({ host_port: Number(e.target.value) })} className={input} />
            </Row>
            <Row label="Username">
              <input value={d.username} onChange={(e) => set({ username: e.target.value })} autoComplete="off" className={input} />
            </Row>
            <Row label="Password">
              <input
                type="password"
                value={password}
                onChange={(e) => setPassword(e.target.value)}
                placeholder={s.password_set ? "saved" : ""}
                autoComplete="new-password"
                className={input}
              />
            </Row>
            <Row label="Encryption">
              <select value={d.tls} onChange={(e) => set({ tls: e.target.value as RestreamSettings["tls"] })} className={input}>
                <option value="none">None</option>
                <option value="verify">TLS</option>
                <option value="noverify">TLS, any certificate</option>
              </select>
            </Row>
          </>
        ) : (
          <Row label="Port">
            <input type="number" value={d.port} onChange={(e) => set({ port: Number(e.target.value) })} className={input} />
          </Row>
        )}
        <Row label="Address" hint="The last part, like /live">
          <input value={d.mount} onChange={(e) => set({ mount: e.target.value })} className={input} />
        </Row>
        <Row label="Name">
          <input value={d.name} maxLength={80} onChange={(e) => set({ name: e.target.value })} placeholder="Safydo" className={input} />
        </Row>
        {d.server === "external" && (
          <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
            <p>List it in the public directory</p>
            <Switch on={d.public} label="List it in the public directory" onClick={() => set({ public: !d.public })} />
          </div>
        )}
        <p className="pt-1 text-xs text-mist">
          {d.server === "external"
            ? "Sending a station or music on to the public needs the owners' permission."
            : "Anyone on your network can listen, also when the web page asks for a login."}
        </p>
        <div className="mt-2 flex items-center gap-3">
          <button
            type="button"
            disabled={busy || same}
            onClick={() => void save(on)}
            className="flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-4 py-1.5 text-sm font-medium text-white disabled:opacity-50"
          >
            {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />} Save
          </button>
          {(err ?? loadErr) && <p className="text-xs text-red-300">{err ?? loadErr}</p>}
        </div>
      </section>
    </>
  );
}
