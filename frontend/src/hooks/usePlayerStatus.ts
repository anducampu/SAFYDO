import { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../api/client";
import { applyAccent } from "../lib/genreColors";
import type { InputLevel, PlayerStatus, SpectrumFrame } from "../types";

function wsUrl(): string {
  const proto = location.protocol === "https:" ? "wss:" : "ws:";
  return `${proto}//${location.host}/ws/status`;
}

function currentGenre(status: PlayerStatus | null) {
  return status?.player.saved.meta;
}

export function usePlayerStatus() {
  const [status, setStatus] = useState<PlayerStatus | null>(null);
  const [connected, setConnected] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const wsRef = useRef<WebSocket | null>(null);
  const retryRef = useRef(0);
  // 20 Hz spectrum frames land here directly — a state update per frame
  // would re-render the whole tree; the Visualizer polls this ref per rAF.
  const bandsRef = useRef<number[] | undefined>(undefined);
  // The Codec Zero live input's meter (20 Hz, no re-render: read by the panel).
  const inputLevelRef = useRef<InputLevel | null>(null);

  const refresh = useCallback(async () => {
    try {
      const data = await api.status();
      setStatus(data);
      applyAccent(currentGenre(data));
      setError(null);
    } catch (e) {
      setError(e instanceof Error ? e.message : "Status unavailable");
    }
  }, []);

  useEffect(() => {
    let alive = true;
    let timer: ReturnType<typeof setTimeout>;
    // Hidden tab: the socket is closed after a grace period, so a phone or PC
    // left on the page does not keep the board's analyzer and 20 Hz frames
    // running. Shown again: reconnect at once.
    let paused = false;
    let hideTimer: ReturnType<typeof setTimeout> | undefined;
    let lastMessage = Date.now();

    const connect = () => {
      if (!alive || paused) return;
      clearTimeout(timer);
      const ws = new WebSocket(wsUrl());
      wsRef.current = ws;
      lastMessage = Date.now();

      // An old socket can close long after the next one opened (a dead link).
      const old = () => wsRef.current !== ws;

      ws.onopen = () => {
        if (old()) return ws.close();
        setConnected(true);
        retryRef.current = 0;
        setError(null);
      };

      ws.onmessage = (ev) => {
        if (old()) return;
        lastMessage = Date.now();
        try {
          const data = JSON.parse(ev.data) as PlayerStatus | SpectrumFrame;
          if ("type" in data && data.type === "spectrum") {
            if (Array.isArray(data.bands)) bandsRef.current = data.bands;
            inputLevelRef.current = data.input ?? null;
            return;
          }
          const full = data as PlayerStatus;
          if (full.spectrum?.bands) bandsRef.current = full.spectrum.bands;
          if (full.spectrum) inputLevelRef.current = full.spectrum.input ?? null;
          setStatus(full);
          // A fresh status is the answer to an earlier failed refresh() too;
          // without this its banner stayed up until the next button press.
          setError(null);
          applyAccent(currentGenre(full));
        } catch {
          /* ignore malformed */
        }
      };

      ws.onclose = () => {
        if (!alive || old()) return;
        setConnected(false);
        // No frames until it reconnects: let the meter fall to rest instead
        // of holding the last level it heard.
        bandsRef.current = [0, 0];
        inputLevelRef.current = null;
        if (paused) return;
        const delay = Math.min(1000 * 2 ** retryRef.current, 15000);
        retryRef.current += 1;
        timer = setTimeout(connect, delay);
        void refresh();
      };

      ws.onerror = () => ws.close();
    };

    // A link that died without closing (WiFi dropped) leaves onclose waiting
    // for TCP to give up, with "Live" and frozen meters on screen. The board
    // sends at least two frames a second, so 5 s of silence means it is gone.
    const watchdog = window.setInterval(() => {
      const ws = wsRef.current;
      if (!paused && ws && ws.readyState === WebSocket.OPEN && Date.now() - lastMessage > 5000) ws.close();
    }, 2000);

    const onVisibility = () => {
      if (document.visibilityState === "hidden") {
        clearTimeout(hideTimer);
        hideTimer = setTimeout(() => {
          paused = true;
          clearTimeout(timer);
          wsRef.current?.close();
        }, 15000);
      } else {
        clearTimeout(hideTimer);
        if (paused) {
          paused = false;
          retryRef.current = 0;
          void refresh();
          connect();
        }
      }
    };
    document.addEventListener("visibilitychange", onVisibility);

    void refresh();
    connect();

    return () => {
      alive = false;
      clearTimeout(timer);
      clearTimeout(hideTimer);
      window.clearInterval(watchdog);
      document.removeEventListener("visibilitychange", onVisibility);
      wsRef.current?.close();
    };
  }, [refresh]);

  return { status, connected, error, refresh, bandsRef, inputLevelRef };
}