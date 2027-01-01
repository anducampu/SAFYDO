import { Usb } from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";
import { usePoll } from "../hooks/usePoll";
import { api } from "../api/client";
import type { UsbAudioPatch, UsbAudioState } from "../types";
import { Switch } from "./CodecZero";

const POLL_MS = 3000;

type Card = UsbAudioState["cards"][number];

const selectCls =
  "min-w-0 rounded-lg border border-white/10 bg-ink px-2 py-1.5 text-sm text-white disabled:opacity-50";
const khz = (rate: number) => `${rate / 1000} kHz`;

/** Every rate the card has, at the chosen bit depth (0: at any). Low to high. */
function ratesOf(c: Card, bits: number): number[] {
  const all = c.formats.filter((f) => !bits || f.bits === bits).flatMap((f) => f.rates);
  return [...new Set(all)].sort((a, b) => a - b);
}

function quality(c: Card): string {
  const rates = ratesOf(c, 0);
  if (!rates.length) return "";
  return `up to ${Math.max(...c.formats.map((f) => f.bits))} bit / ${khz(rates[rates.length - 1])}`;
}

/** Settings -> Hardware: play through a USB sound card. Shown while one is
 * plugged in, or switched on and missing. */
export function UsbAudioHardware() {
  const [s, setS] = useState<UsbAudioState | null>(null);
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState<string | null>(null);

  const live = useRef(true);
  const load = useCallback(() => api.usbAudio().then((v) => live.current && setS(v)).catch(() => undefined), []);
  useEffect(() => {
    live.current = true;
    void load();
    return () => {
      live.current = false;
    };
  }, [load]);
  usePoll(load, POLL_MS); // cards come and go

  const update = async (patch: UsbAudioPatch) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await api.usbAudioUpdate(patch));
      window.dispatchEvent(new Event("safydo:codec-changed"));
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  if (!s || (!s.cards.length && !s.enabled)) return null;
  const chosen = s.cards.find((c) => c.usbid === s.device) ?? (s.device ? undefined : s.cards[0]);
  const pick = s.cards.length > 1 || (s.cards.length > 0 && !chosen);

  return (
    <section>
      <h3 className="mb-1 flex items-center gap-1.5 font-display text-xs uppercase tracking-[0.2em] text-mist">
        <Usb className="h-3.5 w-3.5" /> USB sound card
      </h3>
      <div className="flex items-center justify-between gap-3 py-2 text-sm">
        <div className="min-w-0">
          <p className="truncate font-medium">{chosen?.name ?? "Not plugged in"}</p>
          <p className="text-xs text-mist">
            {chosen
              ? [quality(chosen), s.playing ? "playing here" : "off"].filter(Boolean).join(" · ")
              : "The chosen card is not there. It takes over again when you plug it back in."}
          </p>
        </div>
        <Switch on={s.enabled} busy={busy} onClick={() => void update({ enabled: !s.enabled })} />
      </div>
      {pick && (
        <select
          value={chosen?.usbid ?? ""}
          disabled={busy}
          onChange={(e) => e.target.value && void update({ device: e.target.value })}
          aria-label="USB sound card"
          className={`w-full ${selectCls}`}
        >
          {!chosen && <option value="">Choose a card…</option>}
          {s.cards.map((c) => (
            <option key={c.usbid} value={c.usbid}>
              {c.name}
            </option>
          ))}
        </select>
      )}
      {s.enabled && chosen && chosen.formats.length > 0 && (
        <>
          <div className="grid grid-cols-2 gap-2 py-1 text-xs text-mist">
            <label className="flex min-w-0 flex-col gap-1">
              Sample rate
              <select
                value={s.rate}
                disabled={busy}
                onChange={(e) => void update({ rate: Number(e.target.value) })}
                className={selectCls}
              >
                <option value={0}>Auto (as the stream)</option>
                {ratesOf(chosen, s.bits).map((r) => (
                  <option key={r} value={r}>
                    {khz(r)}
                  </option>
                ))}
              </select>
            </label>
            <label className="flex min-w-0 flex-col gap-1">
              Bit depth
              <select
                value={s.bits}
                disabled={busy}
                onChange={(e) => void update({ bits: Number(e.target.value) })}
                className={selectCls}
              >
                <option value={0}>Auto (highest)</option>
                {[...new Set(chosen.formats.map((f) => f.bits))].map((b) => (
                  <option key={b} value={b}>
                    {b} bit
                  </option>
                ))}
              </select>
            </label>
          </div>
          <p className="text-xs text-mist">
            {s.now ? `Now at ${khz(s.now.rate)}${s.now.bits ? ` / ${s.now.bits} bit` : ""}. ` : ""}
            {s.rate > 0 && s.now && s.now.rate !== s.rate
              ? "The chosen rate is used while the card plays alone: next to Bluetooth or another output it follows theirs. "
              : ""}
            Auto plays every stream at its own rate, unchanged. A higher rate does not add detail.
          </p>
        </>
      )}
      <p className="pt-1 text-xs text-mist">
        Plays by itself, or together with a connected Bluetooth speaker and the other wired outputs. Its level, balance
        and the delay are in Sound Processing.
      </p>
      {(err || s.error) && <p className="pt-1 text-xs text-red-300">{err || s.error}</p>}
    </section>
  );
}
