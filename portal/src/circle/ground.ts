import { attempt, store } from "../shell/store";

/** How the ground is drawn: from straight above, standing up, or photographed from the air. */
export const GROUNDS = ["flat", "city", "photo"] as const;
export type Ground = (typeof GROUNDS)[number];

/** The photographs come through a route beside the map's own tiles, so a portal without it does not offer them. */
export const PHOTO = import.meta.env.DEV || import.meta.env.VITE_NORA_AERIAL === "on";
const KEY = "nora.ground";

const saved = attempt(() => localStorage.getItem(KEY), null) as Ground | null;
/** What was chosen on this device. */
export const ground = store<Ground>(saved && GROUNDS.includes(saved) && (PHOTO || saved !== "photo") ? saved : "city");
export function setGround(next: Ground) {
  attempt(() => localStorage.setItem(KEY, next), undefined);
  ground.set(next);
}
