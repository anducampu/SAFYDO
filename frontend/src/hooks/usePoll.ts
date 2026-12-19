import { useEffect, useRef } from "react";

/**
 * Call `fn` every `ms` while `active`, the way every panel should poll:
 * - never two requests in flight (the next wait starts after the answer), so
 *   a slow backend is not buried under a growing pile of the same request;
 * - nothing while the tab is hidden, and one call straight away when it shows;
 * - nothing while `active` is false (a collapsed panel, a hidden section).
 * The first call is made by the caller (on mount or when data is needed).
 */
export function usePoll(fn: () => Promise<unknown> | unknown, ms: number, active = true): void {
  const fnRef = useRef(fn);
  fnRef.current = fn;

  useEffect(() => {
    if (!active) return;
    let stopped = false;
    let busy = false;
    let timer: number | undefined;

    const run = async () => {
      if (stopped || busy) return;
      if (document.visibilityState === "visible") {
        busy = true;
        try {
          await fnRef.current();
        } catch {
          /* the panel shows its own error */
        } finally {
          busy = false;
        }
      }
      if (!stopped) timer = window.setTimeout(run, ms);
    };
    const onVisible = () => {
      if (document.visibilityState === "visible" && !busy) {
        window.clearTimeout(timer);
        void run();
      }
    };
    timer = window.setTimeout(run, ms);
    document.addEventListener("visibilitychange", onVisible);
    return () => {
      stopped = true;
      window.clearTimeout(timer);
      document.removeEventListener("visibilitychange", onVisible);
    };
  }, [ms, active]);
}
