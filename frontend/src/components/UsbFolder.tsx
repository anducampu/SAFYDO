import { ArrowUp, Folder, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { BrowseResult } from "../types";

const DEFAULT = "SAFYDO Recordings";

/** Settings → Recording: the folder on the USB drive. Browse to one that is
 *  there, or type a new one (it is made by the first recording). */
export function UsbFolder({ folder, busy, onPick }: { folder: string; busy: boolean; onPick: (folder: string) => Promise<unknown> }) {
  const [open, setOpen] = useState(false);
  const [at, setAt] = useState<BrowseResult | null>(null);
  const [text, setText] = useState(folder);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  useEffect(() => setText(folder), [folder]);

  const go = async (path: string) => {
    setLoading(true);
    setError(null);
    try {
      setAt(await api.filesBrowse("usb", path));
      if (path) setText(path);
    } catch {
      setAt(null);
      setError("No USB drive is plugged in. You can still type a folder.");
    } finally {
      setLoading(false);
    }
  };
  const save = async (to: string) => {
    await onPick(to);
    setOpen(false);
  };
  const btn = "rounded-lg px-3 py-1.5 text-xs disabled:opacity-50";
  return (
    <div className="py-2">
      <div className="flex items-center justify-between gap-3">
        <div className="min-w-0">
          <p className="font-medium">Folder on the USB drive</p>
          <p className="truncate text-xs text-mist">{folder}</p>
        </div>
        <button
          type="button"
          onClick={() => {
            setOpen(!open);
            setText(folder);
            if (!open) void go("");
          }}
          className={`${btn} shrink-0 bg-white/5 text-mist hover:bg-white/10 hover:text-white`}
        >
          {open ? "Close" : "Change"}
        </button>
      </div>
      {open && (
        <div className="mt-2 space-y-2 rounded-xl bg-black/20 p-3">
          {error && <p className="text-xs text-mist">{error}</p>}
          {loading && !at && <Loader2 className="h-4 w-4 animate-spin text-mist" />}
          {at && (
            <ul className="max-h-48 overflow-y-auto">
              {at.path && (
                <li>
                  <button type="button" onClick={() => void go(at.parent ?? "")} className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs text-mist hover:bg-white/5">
                    <ArrowUp className="h-3.5 w-3.5 shrink-0" /> Up from {at.path}
                  </button>
                </li>
              )}
              {at.dirs.map((d) => (
                <li key={d.rel}>
                  <button type="button" onClick={() => void go(d.rel)} className="flex w-full items-center gap-2 rounded-lg px-2 py-1.5 text-left text-xs hover:bg-white/5">
                    <Folder className="h-3.5 w-3.5 shrink-0 text-mist" /> <span className="truncate">{d.name}</span>
                  </button>
                </li>
              ))}
              {!at.dirs.length && <li className="px-2 py-1 text-xs text-mist">No folders in here.</li>}
            </ul>
          )}
          <form
            className="flex flex-wrap gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              void save(text);
            }}
          >
            <input
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder="Music/Recordings"
              aria-label="Folder on the USB drive"
              className="min-w-0 flex-1 rounded-lg bg-black/30 px-3 py-1.5 text-xs"
            />
            <button type="submit" disabled={busy || !text.trim()} className={`${btn} bg-[var(--accent)] font-medium text-white`}>
              Save here
            </button>
            {folder !== DEFAULT && (
              <button type="button" disabled={busy} onClick={() => void save(DEFAULT)} className={`${btn} bg-white/5 text-mist hover:text-white`}>
                Default
              </button>
            )}
          </form>
          <p className="text-[11px] text-mist">A new folder is made by the first recording. Recordings already made stay where they are.</p>
        </div>
      )}
    </div>
  );
}
