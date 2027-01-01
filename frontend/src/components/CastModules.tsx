import { useCallback, useEffect, useState } from "react";
import { api } from "../api/client";
import { usePoll } from "../hooks/usePoll";
import type { CastKind, CastStatus } from "../types";

const HINTS: Record<CastKind, string> = {
  airplay: "Play from an iPhone, iPad or Mac: choose this box in the AirPlay list.",
  spotify:
    "Play from the Spotify app: choose this box under Devices. Needs Spotify Premium. Unofficial (librespot), so a change at Spotify can break it.",
};

/** What a phone finds, under the two switches in Settings → General → Modules. */
export function CastHint({ kind, on }: { kind: CastKind; on: boolean }) {
  const [cast, setCast] = useState<CastStatus | null>(null);
  const load = useCallback(() => api.cast().then(setCast).catch(() => {}), []);
  useEffect(() => void load(), [load, on]);
  const state = cast?.kinds[kind];
  usePoll(load, 3000, on);
  return (
    <>
      <p className="text-xs text-mist">{HINTS[kind]}</p>
      {on && state?.enabled && (
        <p className={`text-xs ${state.error ? "text-red-300" : "text-[var(--accent)]"}`}>
          {state.installing
            ? "Installing the receiver, this takes a minute or two…"
            : state.error
              ? `${state.error}. Switch it off and on to try again.`
              : state.installed
                ? `Ready: your phone shows it as "${cast?.name}".`
                : ""}
        </p>
      )}
    </>
  );
}
