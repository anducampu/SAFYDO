import { Check, Loader2, Pencil, RotateCcw } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { EthernetConfig, EthernetStatus, NetworkStatus } from "../types";

// Well-known public resolvers. "Router" = whatever DHCP hands out.
const DNS_PRESETS: { label: string; dns: string[] }[] = [
  { label: "Router", dns: [] },
  { label: "Cloudflare", dns: ["1.1.1.1", "1.0.0.1"] },
  { label: "Google", dns: ["8.8.8.8", "8.8.4.4"] },
  { label: "Quad9", dns: ["9.9.9.9", "149.112.112.112"] },
];

const input =
  "w-full rounded-lg border border-white/10 bg-black/20 px-2.5 py-1.5 text-xs outline-none focus:border-[var(--accent)]";

function sameDns(a: string[], b: string[]) {
  return a.length === b.length && a.every((v, i) => v === b[i]);
}

/** Wired IP settings with a safety net: a change reverts by itself unless kept. */
export function EthernetSettings({ net }: { net: NetworkStatus }) {
  const [st, setSt] = useState<EthernetStatus | null>(null);
  const [editing, setEditing] = useState(false);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);
  const [form, setForm] = useState<EthernetConfig>({ mode: "dhcp", address: "", prefix: 24, gateway: "", dns: [] });
  const [dnsText, setDnsText] = useState("");
  const [left, setLeft] = useState<number | null>(null);

  const load = useCallback(async () => {
    try {
      const s = await api.ethernet();
      setSt(s);
      setLeft(s.pending ? s.pending.seconds_left : null);
    } catch {
      /* the address may be changing under us; the next poll tells */
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  // While a change is on trial: tick the countdown, re-read every 3 s.
  useEffect(() => {
    if (left == null) return;
    const tick = setInterval(() => setLeft((v) => (v == null ? v : Math.max(0, v - 1))), 1000);
    const poll = setInterval(() => void load(), 3000);
    return () => {
      clearInterval(tick);
      clearInterval(poll);
    };
  }, [left != null, load]); // eslint-disable-line react-hooks/exhaustive-deps

  const startEdit = () => {
    const c = st?.config;
    const dhcp = !c || c.mode === "dhcp";
    setForm({
      mode: dhcp ? "dhcp" : "static",
      address: (dhcp ? net.ip4 : c?.address) ?? "",
      prefix: c?.prefix ?? 24,
      gateway: (dhcp ? net.gateway : c?.gateway) ?? "",
      dns: c?.dns ?? [],
    });
    setDnsText((c?.dns ?? []).join(", "));
    setMsg(null);
    setEditing(true);
  };

  const dnsList = dnsText
    .split(/[\s,;]+/)
    .map((d) => d.trim())
    .filter(Boolean);

  const apply = async () => {
    setBusy(true);
    setMsg(null);
    const cfg: EthernetConfig = { ...form, dns: dnsList };
    try {
      const r = await api.ethernetApply(cfg);
      setEditing(false);
      const moved = cfg.mode === "static" && r.new_address && r.new_address !== window.location.hostname;
      setMsg({
        text: moved
          ? `Applying… The box moves to ${r.new_address}. Open http://${r.new_address}/ (or http://${net.mdns}/) and press Keep within ${r.revert_s} s, or it goes back by itself.`
          : `Applying… press Keep within ${r.revert_s} s once the page answers again, or it goes back by itself.`,
      });
      setLeft(r.revert_s);
      setTimeout(() => void load(), 4000);
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  const keep = async () => {
    setBusy(true);
    try {
      await api.ethernetConfirm();
      setMsg({ text: "Kept." });
      setLeft(null);
      await load();
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  const undo = async () => {
    setBusy(true);
    try {
      await api.ethernetRevert();
      setMsg({ text: "Reverting to the previous settings…" });
      setLeft(null);
      setTimeout(() => void load(), 4000);
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  if (!st?.available) return null;
  const pending = st.pending && left != null;

  return (
    <div className="mt-3 border-t border-white/5 pt-3 text-xs">
      {pending && (
        <div className="mb-2 rounded-lg border border-amber-300/30 bg-amber-300/10 p-2">
          <p className="text-amber-100">
            New wired settings on trial — they go back by themselves in <strong>{left} s</strong>.
          </p>
          <div className="mt-2 flex gap-2">
            <button
              type="button"
              disabled={busy}
              onClick={() => void keep()}
              className="flex flex-1 items-center justify-center gap-1 rounded-lg bg-[var(--accent)]/25 py-1.5 font-medium text-[var(--accent)] hover:bg-[var(--accent)]/35 disabled:opacity-40"
            >
              <Check className="h-3.5 w-3.5" /> Keep
            </button>
            <button
              type="button"
              disabled={busy}
              onClick={() => void undo()}
              className="flex flex-1 items-center justify-center gap-1 rounded-lg border border-white/10 py-1.5 hover:bg-white/5 disabled:opacity-40"
            >
              <RotateCcw className="h-3.5 w-3.5" /> Undo now
            </button>
          </div>
        </div>
      )}

      {!editing ? (
        <button
          type="button"
          disabled={busy || !st.iface}
          onClick={startEdit}
          className="flex w-full items-center justify-center gap-1.5 rounded-xl border border-white/10 py-2 transition hover:bg-white/5 disabled:opacity-40"
        >
          <Pencil className="h-3.5 w-3.5" /> Edit wired settings
        </button>
      ) : (
        <form
          className="space-y-2"
          onSubmit={(e) => {
            e.preventDefault();
            void apply();
          }}
        >
          <div className="flex gap-1">
            {(["dhcp", "static"] as const).map((m) => (
              <button
                key={m}
                type="button"
                onClick={() => setForm({ ...form, mode: m })}
                className={`flex-1 rounded-lg border py-1.5 ${
                  form.mode === m
                    ? "border-[var(--accent)] bg-[var(--accent)]/15 text-[var(--accent)]"
                    : "border-white/10 text-mist hover:bg-white/5"
                }`}
              >
                {m === "dhcp" ? "DHCP (automatic)" : "Static IP"}
              </button>
            ))}
          </div>

          {form.mode === "static" && (
            <div className="grid grid-cols-[1fr_4.5rem] gap-2">
              <label className="space-y-0.5">
                <span className="text-mist">IP address</span>
                <input
                  className={input}
                  inputMode="decimal"
                  placeholder="192.168.50.20"
                  value={form.address ?? ""}
                  onChange={(e) => setForm({ ...form, address: e.target.value.trim() })}
                />
              </label>
              <label className="space-y-0.5" title="24 = 255.255.255.0">
                <span className="text-mist">Prefix</span>
                <input
                  className={input}
                  type="number"
                  min={8}
                  max={30}
                  value={form.prefix ?? 24}
                  onChange={(e) => setForm({ ...form, prefix: Number(e.target.value) || 24 })}
                />
              </label>
              <label className="col-span-2 space-y-0.5">
                <span className="text-mist">Gateway (router)</span>
                <input
                  className={input}
                  inputMode="decimal"
                  placeholder="192.168.50.1"
                  value={form.gateway ?? ""}
                  onChange={(e) => setForm({ ...form, gateway: e.target.value.trim() })}
                />
              </label>
            </div>
          )}

          <label className="block space-y-0.5">
            <span className="text-mist">DNS servers {form.mode === "dhcp" && "(empty = from the router)"}</span>
            <input
              className={input}
              placeholder={form.mode === "dhcp" ? "from the router" : "e.g. 1.1.1.1, 9.9.9.9"}
              value={dnsText}
              onChange={(e) => setDnsText(e.target.value)}
            />
          </label>
          <div className="flex flex-wrap gap-1">
            {DNS_PRESETS.filter((p) => form.mode === "dhcp" || p.dns.length).map((p) => (
              <button
                key={p.label}
                type="button"
                onClick={() => setDnsText(p.dns.join(", "))}
                className={`rounded-full border px-2 py-0.5 ${
                  sameDns(dnsList, p.dns) ? "border-[var(--accent)] text-[var(--accent)]" : "border-white/10 text-mist hover:bg-white/5"
                }`}
              >
                {p.label}
              </button>
            ))}
          </div>

          <p className="text-mist">
            Applies on {st.iface ?? "the ethernet adapter"}. If this page cannot reach the box afterwards, the old settings
            come back by themselves after {st.revert_s ?? 120} s.
          </p>
          <div className="flex gap-2">
            <button
              type="submit"
              disabled={busy}
              className="flex flex-1 items-center justify-center gap-1.5 rounded-xl bg-[var(--accent)]/20 py-2 font-medium text-[var(--accent)] hover:bg-[var(--accent)]/30 disabled:opacity-40"
            >
              {busy && <Loader2 className="h-3.5 w-3.5 animate-spin" />} Apply
            </button>
            <button
              type="button"
              onClick={() => setEditing(false)}
              className="flex-1 rounded-xl border border-white/10 py-2 hover:bg-white/5"
            >
              Cancel
            </button>
          </div>
        </form>
      )}

      {msg && <p className={`mt-2 ${msg.error ? "text-red-300" : "text-[var(--accent)]"}`}>{msg.text}</p>}
    </div>
  );
}
