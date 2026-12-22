import { attempt, store } from "../shell/store";

/** How the ground is drawn: from straight above, or standing up. */
export const GROUNDS = ["flat", "city"] as const;
export type Ground = (typeof GROUNDS)[number];

const KEY = "nora.ground";

const saved = attempt(() => localStorage.getItem(KEY), null) as Ground | null;
/** What was chosen on this device. */
export const ground = store<Ground>(saved && GROUNDS.includes(saved) ? saved : "city");
export function setGround(next: Ground) {
  attempt(() => localStorage.setItem(KEY, next), undefined);
  ground.set(next);
}
