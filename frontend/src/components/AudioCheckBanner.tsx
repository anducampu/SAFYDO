import { AlertTriangle, X } from "lucide-react";
import { useEffect, useState } from "react";
import type { AudioCheck } from "../types";

// Closing hides this set of warnings until they clear (the speaker is back, say);
// the next disconnect shows the banner again. Kept per browser.
const DISMISSED_KEY = "safydo.audioCheckDismissed";

interface Props {
  check?: AudioCheck | null;
}

const LABELS: Record<string, string> = {
  primary_mac_empty: "No Bluetooth speaker configured",
  bluetooth_not_connected: "Bluetooth speaker disconnected",
  mpv_service_inactive: "Player service not running",
  mpv_socket_missing: "Player not ready — connect a Bluetooth speaker",
  audio_device_mismatch: "Audio output mismatch — retry play",
  playback_not_active: "Playback not active",
};

// audio_check already carries "mpv_socket_missing" (system.py _light_audio_check
// derives it from the same mpv.available() call), so no separate readiness flag
// is needed — a second one only produced an unreachable branch.
export function AudioCheckBanner({ check }: Props) {
  const failures = check && !check.ok ? (check.failures ?? []) : [];
  const key = [...failures].sort().join(",");
  const [dismissed, setDismissed] = useState(() => localStorage.getItem(DISMISSED_KEY) ?? "");

  // Once the warnings clear, forget the dismissal: a new problem shows again.
  useEffect(() => {
    if (check && !key && dismissed) {
      localStorage.removeItem(DISMISSED_KEY);
      setDismissed("");
    }
  }, [check, key, dismissed]);

  const items = failures.map((f) => LABELS[f] ?? f);
  if (!items.length || key === dismissed) return null;

  const close = () => {
    localStorage.setItem(DISMISSED_KEY, key);
    setDismissed(key);
  };

  return (
    <div className="flex items-start gap-2 rounded-xl border border-amber-500/30 bg-amber-500/10 px-4 py-3 text-sm text-amber-100">
      <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0" />
      <ul className="flex-1 space-y-0.5 text-xs">
        {items.map((msg) => (
          <li key={msg}>{msg}</li>
        ))}
      </ul>
      <button
        type="button"
        onClick={close}
        aria-label="Close"
        title="Hide until it happens again"
        className="-my-1 -mr-2 shrink-0 rounded-full p-1 text-amber-100/70 hover:bg-amber-500/20 hover:text-amber-50"
      >
        <X className="h-4 w-4" />
      </button>
    </div>
  );
}
