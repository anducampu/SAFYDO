import { Loader2 } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import type { BtAdapterState } from "../types";

/** Settings -> Bluetooth: the onboard chip or a USB dongle. Shown when a dongle
 * is plugged in, or was chosen. */
export function BtAdapter() {
  const [s, setS] = useState<BtAdapterState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const load = useCallback(() => api.btAdapter().then(setS).catch(() => undefined), []);
  useEffect(() => {
    void load();
    const t = setInterval(() => {
      if (!document.hidden) void load();
    }, 5000);
    return () => clearInterval(t);
  }, [load]);

  const choose = async (adapter: "onboard" | "dongle") => {
    if (adapter === s?.adapter && adapter === s.active) return;
    setBusy(true);
    setErr(null);
    try {
      setS(await api.setBtAdapter(adapter));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "The switch failed");
      void load();
    } finally {
      setBusy(false);
    }
  };

  if (!s || !s.onboard || (!s.dongle && s.adapter === "onboard")) return null;

  return (
    <div className="flex items-center justify-between gap-3 py-2 text-sm">
      <div className="min-w-0">
        <p className="flex items-center gap-1.5 font-medium">
          Adapter {busy && <Loader2 className="h-3.5 w-3.5 animate-spin text-mist" />}
        </p>
        <p className="text-xs text-mist">
          {busy
            ? "Switching, up to half a minute. The music stops meanwhile."
            : s.note ||
              `${s.dongle ? `Found: ${s.dongle.name || "USB dongle"}. ` : ""}Pair your speaker once with each adapter.`}
        </p>
        {err && <p className="text-xs text-red-300">{err}</p>}
      </div>
      <div className="flex shrink-0 overflow-hidden rounded-lg border border-white/10">
        {(["onboard", "dongle"] as const).map((a) => (
          <button
            key={a}
            type="button"
            disabled={busy || (a === "dongle" && !s.dongle)}
            onClick={() => void choose(a)}
            className={`px-3 py-1.5 text-xs transition-colors disabled:opacity-50 ${
              s.adapter === a ? "bg-[var(--accent)] text-white" : "text-mist hover:bg-white/5"
            }`}
          >
            {a === "onboard" ? "Onboard" : "USB dongle"}
          </button>
        ))}
      </div>
    </div>
  );
}
