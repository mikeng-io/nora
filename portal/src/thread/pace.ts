// What the portal draws by itself must never be felt. It draws less often, then smaller, then not
// at all, before anything a person does has to wait for it.
import { attempt, store } from "../shell/store";

const KEY = "nora.moving";
/** Whether what lies behind the page moves on this device. */
export const moving = store(attempt(() => localStorage.getItem(KEY), null) !== "no");
export function setMoving(on: boolean) {
  attempt(() => (on ? localStorage.removeItem(KEY) : localStorage.setItem(KEY, "no")), undefined);
  moving.set(on);
}

const less = matchMedia("(prefers-reduced-motion: reduce)");
export const still = () => less.matches || !moving.get();
/** For what says that Nora is at work: the switch is for the thread behind the pages, so only the device's own setting holds it still. */
export const reduced = () => less.matches;

/** Calls back when `still()` may have changed. */
export function onStill(l: () => void) {
  less.addEventListener("change", l);
  const off = moving.subscribe(l);
  return () => (less.removeEventListener("change", l), off());
}

/** How long a drift may wait between two pictures of it: nobody sees more, and the battery does. */
export const DRIFT = 30;

/** How much a device is asked for: 0 is everything, 1 fewer dots, 2 nothing that moves by itself. */
export type Ease = 0 | 1 | 2;

/** Watches the time between frames and asks less of a device that cannot keep up: its glass turns solid first of all. */
export function watch(ease: (to: Ease) => void = () => {}) {
  let level: Ease = 0;
  let slow = 0, seen = 0;
  return (gap: number) => {
    // A long gap is a page that was away, not one that is slow.
    if (gap > 250 || level === 2) return;
    seen++;
    if (gap > 26) slow++;
    if (seen < 90) return;
    if (slow > 30) {
      document.documentElement.dataset.solid = "";
      ease((level = (level + 1) as Ease));
    }
    seen = slow = 0;
  };
}
