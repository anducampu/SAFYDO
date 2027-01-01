import { Volume2, VolumeX } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { useRangeCommit } from "../hooks/useRangeCommit";

// After the box has answered, the chosen level stays this long: a status read
// before the change can still arrive (one a second) and would pull it back.
const SETTLE_MS = 2000;

interface Props {
  volume: number;
  hwVolume?: number | null;
  followHardware?: boolean;
  speakerIgnoresVolume?: boolean;
  /** Connected speaker has no remote volume: only the player's level exists. */
  speakerNoRemoteVolume?: boolean;
  /** The saved level: in sync mode mpv.volume is a fixed 100 and says nothing. */
  volumeConfig?: number;
  /** FM transmitter on: mpv sits at 100 %, the level is volumeConfig. */
  volumeSplit?: boolean;
  /** Below 1 while an alarm rises or the sleep timer fades out. */
  fade?: number;
  /** Every output muted (mpv's mute); the speaker icon toggles it. */
  muted?: boolean;
  onChange: () => void;
}

export function VolumeSlider({
  volume,
  hwVolume,
  followHardware = false,
  speakerIgnoresVolume = false,
  speakerNoRemoteVolume = false,
  volumeConfig,
  volumeSplit = false,
  fade = 1,
  muted = false,
  onChange,
}: Props) {
  const onPlayer = !followHardware || speakerIgnoresVolume || speakerNoRemoteVolume;
  const set = onPlayer
    ? volumeSplit
      ? volumeConfig ?? volume
      : volume
    : hwVolume ?? volumeConfig ?? volume;
  // What is heard now, not where a running fade will end.
  const source = Math.round(set * fade);
  const [local, setLocal] = useState(source);
  // While a finger is on it the slider is the user's: a running fade changes
  // `source` every second, and its level would be sent instead of theirs.
  const [held, setHeld] = useState(false);

  // From letting go until the box reports the new level: the slider stays where
  // it was put instead of jumping back to the old one in between.
  const [settling, setSettling] = useState(false);
  const settleTimer = useRef<number | undefined>(undefined);
  useEffect(() => () => window.clearTimeout(settleTimer.current), []);

  useEffect(() => {
    if (!held && !settling) setLocal(source);
  }, [source, held, settling]);

  useEffect(() => {
    if (!held) return;
    // Wherever it is let go. After the native change event, which commits.
    const end = () => window.setTimeout(() => setHeld(false), 0);
    window.addEventListener("pointerup", end);
    window.addEventListener("pointercancel", end);
    return () => {
      window.removeEventListener("pointerup", end);
      window.removeEventListener("pointercancel", end);
    };
  }, [held]);

  const commitSeq = useRef(0);

  const commit = async (v: number) => {
    const seq = ++commitSeq.current;
    window.clearTimeout(settleTimer.current);
    setSettling(true);
    setLocal(v);
    try {
      await api.volume(v);
      if (seq !== commitSeq.current) return;
      onChange();
      settleTimer.current = window.setTimeout(() => setSettling(false), SETTLE_MS);
    } catch {
      // Not changed: back to the level the box reports.
      if (seq === commitSeq.current) setSettling(false);
    }
  };

  const rangeRef = useRangeCommit((v) => void commit(v));

  const [mutedLocal, setMutedLocal] = useState(muted);
  useEffect(() => setMutedLocal(muted), [muted]);

  const toggleMute = async () => {
    const next = !mutedLocal;
    setMutedLocal(next);
    try {
      await api.mute(next);
    } catch {
      setMutedLocal(!next);
    }
    onChange();
  };

  const toggleFollow = async () => {
    try {
      await api.volumeFollow(!followHardware);
    } catch {
      /* the status re-read below puts the checkbox back where it really is */
    }
    onChange();
  };

  return (
    <div className="glass rounded-xl px-4 py-3">
      <div className="flex items-center gap-3">
        <button
          type="button"
          onClick={() => void toggleMute()}
          aria-pressed={mutedLocal}
          aria-label={mutedLocal ? "Unmute all" : "Mute all"}
          title={mutedLocal ? "Unmute all" : "Mute all"}
          className="-m-1 shrink-0 rounded-full p-1 transition-colors hover:bg-white/10"
        >
          {mutedLocal ? (
            <VolumeX className="h-5 w-5 text-red-300" />
          ) : (
            <Volume2 className="h-5 w-5 text-mist" />
          )}
        </button>
        <input
          ref={rangeRef}
          type="range"
          min={0}
          max={100}
          value={local}
          onPointerDown={() => setHeld(true)}
          onChange={(e) => setLocal(Number(e.target.value))}
          className={`h-1.5 w-full cursor-pointer appearance-none rounded-full bg-white/10 accent-[var(--accent)] ${
            mutedLocal ? "opacity-40" : ""
          }`}
          aria-label={
            followHardware
              ? "Volume (synced with speaker)"
              : "Volume"
          }
        />
        <span className="w-8 text-right text-sm tabular-nums text-mist">
          {local}
        </span>
      </div>
      <label className="mt-2 flex cursor-pointer items-center justify-end gap-2 text-xs text-mist">
        <span>Sync with speaker</span>
        <input
          type="checkbox"
          checked={followHardware}
          onChange={() => void toggleFollow()}
          className="accent-[var(--accent)]"
        />
      </label>
      {volumeSplit && (
        <p className="mt-1 text-right text-[10px] text-mist/60">
          FM transmitter on: this sets the speaker and wired outputs; FM has its own volume (Settings → FM TX)
        </p>
      )}
      {followHardware && (
        <p className="mt-1 text-right text-[10px] text-mist/60">
          {speakerNoRemoteVolume
            ? "This speaker has no remote volume, so the slider only sets the player's level"
            : speakerIgnoresVolume
              ? "This speaker ignores volume commands, so the slider only sets the player's level"
              : "Slider and speaker buttons control the same volume"}
        </p>
      )}
    </div>
  );
}