import { attempt } from "../shell/store";

declare module "@tanstack/react-router" {
  /** The session ended by itself while the page was open. */
  interface HistoryState { ended?: boolean }
}

/** Where somebody wanted to go before they had to sign in, when it is a page of this portal other than its first and this door. Anybody can write such a link, so it is read as the browser would read it. */
export function wanted(next: unknown): string | undefined {
  const url = typeof next === "string" ? attempt(() => new URL(next, location.origin), null) : null;
  if (url?.origin !== location.origin) return undefined;
  // The router takes an address whatever its case and however it is coded.
  const path = attempt(() => decodeURIComponent(url.pathname), "//");
  if (/^\/(\/|sign-in\/*$)/i.test(path)) return undefined;
  const to = url.pathname + url.search + url.hash;
  return to === "/" ? undefined : to;
}
