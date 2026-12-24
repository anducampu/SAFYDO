import { Download, ExternalLink, Loader2 } from "lucide-react";
import { useEffect, useState } from "react";
import { api } from "../api/client";
import type { HttpsStatus } from "../types";

const secure = window.location.protocol === "https:";

/** This page's address with another scheme (both on their default ports). */
const address = (scheme: "http" | "https") => `${scheme}://${window.location.hostname}/`;

/**
 * Settings → System: optional HTTPS with a certificate authority of the box's
 * own (scripts/web_tls.sh). HTTP keeps working next to it, except with the web
 * login on: then nginx sends browsers to HTTPS.
 */
export function Https({ row }: { row: string }) {
  const [st, setSt] = useState<HttpsStatus | null>(null);
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ text: string; error?: boolean } | null>(null);

  useEffect(() => {
    api
      .https()
      .then(setSt)
      .catch((e) => setMsg({ text: e instanceof Error ? e.message : "Unavailable", error: true }));
  }, []);

  const toggle = async () => {
    if (!st) return;
    setBusy(true);
    setMsg(null);
    try {
      const next = await api.setHttps(!st.enabled);
      // The page may be on an address that just closed, or is redirected now.
      const move = next.enabled ? next.login && !secure : secure;
      if (move) {
        setMsg({ text: next.enabled ? "On. Moving to the secure address…" : "Off. Moving to the plain address…" });
        window.setTimeout(() => window.location.assign(address(next.enabled ? "https" : "http")), 2000);
        return;
      }
      setSt(next);
    } catch (e) {
      setMsg({ text: e instanceof Error ? e.message : "Saving failed", error: true });
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2 py-1">
      <div className={row}>
        <div className="min-w-0">
          <p className="font-medium">Encrypted connection</p>
          <p className="text-xs text-mist">
            {!st
              ? "…"
              : !st.enabled
                ? "Off: this page and its password travel unencrypted on your network"
                : secure
                  ? "On, and this page is using it"
                  : "On, but this page is open over plain HTTP"}
          </p>
        </div>
        <button
          type="button"
          role="switch"
          aria-checked={st?.enabled ?? false}
          aria-label="Encrypted connection"
          disabled={busy || !st}
          onClick={() => void toggle()}
          className={`relative h-6 w-11 shrink-0 rounded-full transition-colors disabled:opacity-50 ${
            st?.enabled ? "bg-[var(--accent)]" : "bg-white/15"
          }`}
        >
          <span
            className={`absolute top-0.5 h-5 w-5 rounded-full bg-white transition-all ${st?.enabled ? "left-[1.375rem]" : "left-0.5"}`}
          />
        </button>
      </div>

      {busy && (
        <p className="flex items-center gap-1.5 text-[11px] text-mist">
          <Loader2 className="h-3.5 w-3.5 animate-spin" /> Setting up…
        </p>
      )}
      {msg && <p className={`text-[11px] ${msg.error ? "text-red-300" : "text-[var(--accent)]"}`}>{msg.text}</p>}

      {st?.enabled && (
        <>
          <div className="flex flex-wrap items-center gap-2">
            <a
              href="/safydo-ca.crt"
              className="flex items-center gap-1.5 rounded-lg bg-[var(--accent)] px-3 py-1.5 text-xs font-medium text-white"
            >
              <Download className="h-3.5 w-3.5" /> Download certificate
            </a>
            {!secure && (
              <a
                href={address("https")}
                className="flex items-center gap-1.5 rounded-lg border border-white/10 px-3 py-1.5 text-xs hover:bg-white/5"
              >
                <ExternalLink className="h-3.5 w-3.5" /> Open the secure page
              </a>
            )}
          </div>
          <p className="text-[11px] leading-relaxed text-mist">
            Install the certificate once on each phone or computer, then open <strong>https://{st.host}</strong>. Without
            it the connection is still encrypted, but the browser warns that it doesn't know this box.
          </p>
          <details className="text-[11px] leading-relaxed text-mist">
            <summary className="cursor-pointer text-white">How to install it</summary>
            <ul className="mt-1 list-disc space-y-1 pl-4">
              <li>
                <strong>Android:</strong> Settings → search for "CA certificate" → Install anyway → pick the file.
              </li>
              <li>
                <strong>iPhone, iPad:</strong> open this page in Safari and download. Settings → Profile Downloaded →
                Install. Then General → About → Certificate Trust Settings → switch it on.
              </li>
              <li>
                <strong>Windows:</strong> open the file → Install Certificate → Place all certificates in the following
                store → Trusted Root Certification Authorities.
              </li>
              <li>
                <strong>Mac:</strong> open the file, find it in Keychain Access, and under Trust choose Always Trust.
              </li>
              <li>
                <strong>Linux, and Firefox if it still warns:</strong> import it in the browser's certificate settings,
                under Authorities, and trust it for websites.
              </li>
            </ul>
            <p className="mt-2">
              It is called <strong>{st.ca_name}</strong>. This box can only vouch for .local names and private
              addresses with it, never for sites on the internet. To check it is the right one, compare the SHA-256
              fingerprint your device shows:
            </p>
            <p className="mt-1 break-all font-mono text-[10px]">{st.ca_fingerprint}</p>
          </details>
        </>
      )}

      <p className="text-[10px] leading-relaxed text-mist">
        {st?.enabled && st.login
          ? "With the web login on, browsers are sent to HTTPS before they ask for the password. "
          : "Plain HTTP keeps working next to it; with the web login on, browsers are sent to HTTPS. "}
        Locked out? Over SSH: <code>sudo /opt/rpi-audio-player/scripts/web_tls.sh disable</code>
      </p>
    </div>
  );
}
