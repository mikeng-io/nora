// The one zone whose clock the whole page shows: the installation's, where the group's days are.
import { attempt, store } from "./shell/store";

const KEPT = "nora.zone";
/** What the browser calls a zone, or null for one it does not know: no time could be written in that. */
const known = (name: string | null | undefined) => (name ? attempt(() => new Intl.DateTimeFormat("en", { timeZone: name }).resolvedOptions().timeZone, null) : null);

/** Until Nora has named it on this device it is the device's own. */
export const zone = store(known(attempt(() => localStorage.getItem(KEPT), null)) ?? known(new Intl.DateTimeFormat().resolvedOptions().timeZone) ?? "UTC");

/** Nora named it. The device keeps it, so that the next visit starts right. Says whether times are told anew by it. */
export function setZone(name: string): boolean {
  const next = known(name), was = zone.get();
  if (!next) return false;
  attempt(() => localStorage.setItem(KEPT, next), undefined);
  zone.set(next);
  return next !== was;
}
