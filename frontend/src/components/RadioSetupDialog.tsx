import { CheckCircle2, Loader2, Radio } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { RadioSetupStatus } from "../types";
import { Modal } from "./Modal";

interface Props {
  open: boolean;
  onClose: () => void;
}

const btn = "rounded-full px-4 py-2 text-sm font-medium disabled:opacity-40";
const primary = `${btn} bg-[var(--accent)] text-white`;
const secondary = `${btn} bg-white/10`;

/** DABBoard setup, start to finish: fetch from uGreen → licence → install → reboot. */
export function RadioSetupDialog({ open, onClose }: Props) {
  const [s, setS] = useState<RadioSetupStatus | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const [rebooting, setRebooting] = useState(false);

  const phase = s?.phase ?? "idle";
  const working = phase === "fetching" || phase === "installing";

  useEffect(() => {
    if (!open) return;
    void api.radioSetup().then(setS).catch(() => {});
  }, [open]);

  // Poll only while the board is downloading or installing.
  useEffect(() => {
    if (!open || !working) return;
    const t = window.setInterval(() => {
      void api
        .radioSetup()
        .then((next) => {
          setS(next);
          if (next.phase === "done") window.dispatchEvent(new Event("safydo:config-changed"));
        })
        .catch(() => {});
    }, 1000);
    return () => window.clearInterval(t);
  }, [open, working]);

  const act = async (fn: () => Promise<RadioSetupStatus>) => {
    setBusy(true);
    setErr(null);
    try {
      setS(await fn());
    } catch (e) {
      setErr(e instanceof Error ? e.message : "Something went wrong");
    } finally {
      setBusy(false);
    }
  };

  const close = () => {
    // Leaving at the licence step is a decline: the downloaded bundle goes.
    if (phase === "licence") void api.radioSetupCancel().catch(() => {});
    onClose();
  };

  const reboot = () => {
    setRebooting(true);
    void api.reboot().catch((e) => {
      setRebooting(false);
      setErr(e instanceof Error ? e.message : "Reboot failed");
    });
  };

  const footer = (() => {
    if (phase === "licence")
      return (
        <div className="flex justify-end gap-2">
          <button type="button" className={secondary} disabled={busy} onClick={() => void act(api.radioSetupCancel)}>
            Decline
          </button>
          <button type="button" className={primary} disabled={busy} onClick={() => void act(api.radioSetupInstall)}>
            Accept and install
          </button>
        </div>
      );
    if (phase === "done")
      return (
        <div className="flex justify-end gap-2">
          <button type="button" className={secondary} disabled={rebooting} onClick={onClose}>
            Later
          </button>
          <button type="button" className={primary} disabled={rebooting} onClick={reboot}>
            {rebooting ? "Rebooting…" : "Reboot now"}
          </button>
        </div>
      );
    if (working) return null;
    return (
      <div className="flex justify-end gap-2">
        <button type="button" className={secondary} onClick={close}>
          Not now
        </button>
        <button type="button" className={primary} disabled={busy} onClick={() => void act(api.radioSetupFetch)}>
          {phase === "error" ? "Try again" : "Download and show licence"}
        </button>
      </div>
    );
  })();

  return (
    <Modal open={open} onClose={working ? () => {} : close} title="Set up the FM tuner" footer={footer}>
      <div className="space-y-3 text-sm">
        {(phase === "idle" || phase === "error") && (
          <>
            <p className="flex items-center gap-2 font-medium">
              <Radio className="h-4 w-4 text-[var(--accent)]" /> A uGreen DABBoard is fitted on the header.
            </p>
            <p className="text-mist">
              It needs uGreen's driver. Its licence doesn't allow anyone else to pass it on, so SAFYDO can't include
              it: the box downloads it from <b>ugreen.eu</b> (about 11 MB) and shows you uGreen's licence. Nothing is
              installed unless you accept.
            </p>
            <p className="text-xs text-mist">Needs an internet connection. Connect an FM antenna to the SMA socket too.</p>
          </>
        )}
        {phase === "fetching" && (
          <p className="flex items-center gap-2 text-mist">
            <Loader2 className="h-4 w-4 animate-spin" /> Downloading from ugreen.eu and checking it…
          </p>
        )}
        {phase === "licence" && (
          <>
            <p className="text-mist">uGreen's licence for the driver, as it comes in their download:</p>
            <pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-xl bg-black/30 p-3 font-mono text-xs">
              {s?.licence}
            </pre>
            <p className="text-xs text-mist">
              This is an agreement between you and uGreen: non-commercial use only, and the driver must not be copied
              to others, changed or taken apart. SAFYDO keeps the date you accepted.
            </p>
          </>
        )}
        {phase === "installing" && (
          <p className="flex items-center gap-2 text-mist">
            <Loader2 className="h-4 w-4 animate-spin" /> Installing the driver and switching the tuner on… (up to a
            minute)
          </p>
        )}
        {phase === "done" && (
          <>
            <p className="flex items-center gap-2 font-medium">
              <CheckCircle2 className="h-4 w-4 text-emerald-400" /> Installed.
            </p>
            <p className="text-mist">
              The tuner starts after a reboot. Then the <b>FM radio</b> panel appears on the main page.
            </p>
          </>
        )}
        {phase === "error" && s?.error && (
          <p className="rounded-xl border border-red-500/30 bg-red-500/10 px-3 py-2 text-xs text-red-200">{s.error}</p>
        )}
        {phase === "error" && (
          <p className="text-xs text-mist">
            Without internet on the box: download <code>Files_v16.zip</code> from uGreen elsewhere, copy it over and
            run <code>sudo /opt/rpi-audio-player/scripts/radio_setup.sh --zip FILE</code> (see docs/radio.md).
          </p>
        )}
        {err && <p className="text-xs text-red-300">{err}</p>}
      </div>
    </Modal>
  );
}
