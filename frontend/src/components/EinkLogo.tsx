import { Loader2, Upload, X } from "lucide-react";
import { useState } from "react";
import { api, logoUrl } from "../api/client";
import type { EinkStyle, Stream } from "../types";

const STYLES: { id: EinkStyle; label: string }[] = [
  { id: "auto", label: "Automatic" },
  { id: "flat", label: "Solid" },
  { id: "photo", label: "Dots" },
  { id: "mono", label: "No red" },
  { id: "invert", label: "Inverted" },
];

/** Station editor: the logo as the e-paper shows it, one tap to choose a version,
 * or a picture used only there. Saved at once, like the logo itself. */
export function EinkLogo({ stream, onSaved }: { stream: Stream; onSaved: (s: Stream) => void }) {
  const [busy, setBusy] = useState(false);
  const [err, setErr] = useState("");
  const [gone, setGone] = useState<Set<string>>(new Set());
  const file = stream.eink_logo || stream.logo;

  const act = async (fn: () => Promise<Stream>) => {
    setBusy(true);
    setErr("");
    try {
      onSaved(await fn());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="mt-1.5 rounded-lg border border-white/10 p-2 text-[11px] text-mist">
      <div className="flex flex-wrap gap-2" role="radiogroup" aria-label="E-paper logo">
        {file &&
          STYLES.filter((s) => !gone.has(`${file}/${s.id}`)).map((s) => {
            const on = (stream.eink ?? "auto") === s.id;
            return (
              <button
                key={`${file}/${s.id}`}
                type="button"
                role="radio"
                aria-checked={on}
                disabled={busy}
                onClick={() => void act(() => api.setEink(stream.id, { eink: s.id }))}
                className={`flex flex-col items-center gap-1 rounded-lg border p-1.5 ${
                  on ? "border-[var(--accent)] bg-white/10 text-white" : "border-white/10"
                }`}
              >
                <img
                  src={`${logoUrl(file)}/epaper/${s.id}`}
                  alt=""
                  width={64}
                  height={64}
                  style={{ imageRendering: "pixelated" }}
                  onError={() => setGone((g) => new Set(g).add(`${file}/${s.id}`))}
                />
                {s.label}
              </button>
            );
          })}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1.5">
        <label
          className={`flex cursor-pointer items-center gap-1 rounded-md bg-white/5 px-2 py-1 hover:bg-white/10 hover:text-white ${
            busy ? "pointer-events-none opacity-50" : ""
          }`}
        >
          {busy ? <Loader2 className="h-3 w-3 animate-spin" /> : <Upload className="h-3 w-3" />} Own picture for the
          e-paper
          <input
            type="file"
            accept="image/png,image/jpeg,image/gif,image/webp,image/x-icon,.ico"
            className="hidden"
            onChange={(e) => {
              const f = e.target.files?.[0];
              e.target.value = "";
              if (f) void act(() => api.uploadEinkLogo(stream.id, f).then((r) => r.stream));
            }}
          />
        </label>
        {stream.eink_logo && (
          <button
            type="button"
            disabled={busy}
            onClick={() => void act(() => api.setEink(stream.id, { eink_logo: "" }))}
            className="flex items-center gap-1 rounded-md bg-white/5 px-2 py-1 hover:bg-white/10 hover:text-white"
          >
            <X className="h-3 w-3" /> Back to the station's logo
          </button>
        )}
        <span>Best: 64x64 PNG in black, white and red. The original logo stays as it is.</span>
      </div>
      {err && <p className="mt-1 text-amber-300">{err}</p>}
    </div>
  );
}
