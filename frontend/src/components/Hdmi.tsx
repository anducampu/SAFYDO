import { Monitor } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePoll } from "../hooks/usePoll";
import { api } from "../api/client";
import type { HdmiPatch, HdmiResolution, HdmiState } from "../types";
import { Switch } from "./CodecZero";

const POLL_MS = 3000;
const size = ([w, h]: [number, number]) => (w ? `${w} × ${h}` : "");

/** Settings -> Hardware: picture and sound on an HDMI screen. Shown while one is
 * connected, or something is switched on. */
export function HdmiHardware() {
  const [s, setS] = useState<HdmiState | null>(null);
  const [busy, setBusy] = useState(false);
  const [restarting, setRestarting] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const live = useRef(true);
  const load = useCallback(() => api.hdmi().then((v) => live.current && setS(v)).catch(() => undefined), []);
  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [load]);
  usePoll(load, POLL_MS); // screens come and go

  const update = async (patch: HdmiPatch) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.hdmiUpdate(patch));
      window.dispatchEvent(new Event("safydo:codec-changed"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  const restart = async () => {
    setRestarting(true);
    try {
      await api.reboot();
    } catch (e) {
      setRestarting(false);
      setErr(e instanceof Error ? e.message : "Something went wrong");
    }
  };

  if (!s || (!s.connected && !s.picture && !s.sound)) return null;
  const on = s.picture || s.sound;

  return (
    <section>
      <h3 className="mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist">
        <Monitor className="h-3.5 w-3.5" /> HDMI screen
      </h3>
      <p className="truncate text-sm font-medium">{s.connected ? s.name || "Screen" : "Not connected"}</p>
      <p className="text-xs text-mist">
        {s.connected
          ? [size(s.native), s.takes_sound ? "takes sound" : "no sound", s.asleep ? "asleep, wakes when music plays" : ""]
              .filter(Boolean)
              .join(" · ")
          : "Starts again when you connect a screen."}
      </p>
      <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
        <div className="min-w-0">
          <p>Picture</p>
          <p className="text-xs text-mist">What is playing, with the logo or cover and a level meter</p>
        </div>
        <Switch on={s.picture} busy={busy} onClick={() => void update({ picture: !s.picture })} />
      </div>
      {(s.takes_sound || s.sound) && (
        <div className="flex items-center justify-between gap-3 py-1.5 text-sm">
          <div className="min-w-0">
            <p>Sound</p>
            <p className="text-xs text-mist">
              A screen can take sound and still have no speakers: check with Test L / R in Sound Processing
              {s.sound && !s.picture ? ". HDMI needs a video signal for sound, so the screen stays black" : ""}
            </p>
          </div>
          <Switch on={s.sound} busy={busy} onClick={() => void update({ sound: !s.sound })} />
        </div>
      )}
      {on && (
        <label className="flex items-center justify-between gap-3 py-1.5 text-sm">
          Resolution
          <select
            value={s.resolution}
            disabled={busy}
            onChange={(e) => void update({ resolution: e.target.value as HdmiResolution })}
            className="min-w-0 rounded-lg border border-white/10 bg-ink px-2 py-1.5 text-sm text-white disabled:opacity-50"
          >
            <option value="auto">Automatic</option>
            <option value="1080p">1920 × 1080</option>
            <option value="720p">1280 × 720</option>
          </select>
        </label>
      )}
      {s.restart_needed && (
        <div className="flex items-center justify-between gap-3 rounded-lg bg-white/5 px-3 py-2 text-xs">
          <span>
            {size(s.wanted) || "The picture"} starts after a restart. Now: {size(s.now) || "no picture"}.
          </span>
          <button
            type="button"
            disabled={restarting}
            onClick={() => void restart()}
            className="shrink-0 rounded-lg bg-white/10 px-2.5 py-1 transition-colors hover:bg-white/20 disabled:opacity-50"
          >
            {restarting ? "Restarting…" : "Restart now"}
          </button>
        </div>
      )}
      {(err || s.error) && <p className="pt-1 text-xs text-red-300">{err || s.error}</p>}
    </section>
  );
}
