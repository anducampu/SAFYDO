import { lazy, type ComponentType } from "react";

const RELOADED = "safydo.partReloaded";

/** A part of the page that is loaded when it is first needed, or by preload().
 *
 * After an update the box no longer has the files an open page asks for: that
 * page is loaded anew, once a minute at most so a real fault can't loop. */
// eslint-disable-next-line @typescript-eslint/no-explicit-any -- as React.lazy has it
export function lazyPart<T extends ComponentType<any>>(load: () => Promise<{ default: T }>) {
  const Part = lazy(() =>
    load().catch((e: unknown) => {
      const last = Number(sessionStorage.getItem(RELOADED) ?? 0);
      if (Date.now() - last < 60_000) throw e;
      sessionStorage.setItem(RELOADED, String(Date.now()));
      window.location.reload();
      return new Promise<{ default: T }>(() => {});
    }),
  );
  return { Part, preload: () => void load().catch(() => {}) };
}
