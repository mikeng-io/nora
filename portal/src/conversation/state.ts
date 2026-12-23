import type { AskedAbout } from "../api/proposed";
import { store } from "../shell/store";
import { ownStorage, point, unsent } from "./unsent";

/** Where the conversation has a place beside the page. On anything narrower it lies over it. */
export const WIDE = "(min-width: 1100px)";
const beside = matchMedia(WIDE), roomy = matchMedia("(min-width: 1440px)");
const KEPT = "talk", shown = store(false);

/** Whether the conversation is open, what it was opened about, and whether she wrote something in it that was not looked at. */
export const talk = {
  open: {
    ...shown,
    /** Beside a page it is a choice, which this device keeps for its person. */
    set(open: boolean) {
      if (beside.matches) ownStorage.setItem(KEPT, open ? "open" : "shut");
      shown.set(open);
    },
  },
  /** It belongs to the words being typed, and is kept with them. */
  about: { get: () => unsent.get().about, set: (about: AskedAbout | null) => point({ about }), use: () => unsent.use().about },
  wrote: store(false),
};

// A window that changes its shape closes what no longer fits beside the page, before it is drawn over it, and opens nothing.
beside.addEventListener("change", () => { if (!beside.matches) shown.set(false); });

/** As its person left it on this device, and until they choose, open only where there is plenty of room. It never begins over a page. */
export function asLeft() {
  const kept = ownStorage.getItem(KEPT);
  shown.set(beside.matches && (kept ? kept === "open" : roomy.matches));
}

/** Opens it with the cursor where one writes. */
export function toTalk() {
  talk.open.set(true);
  requestAnimationFrame(() => document.getElementById("say")?.focus({ preventScroll: true }));
}

/** Only a page that `refers` may offer to ask about something: its name is Nora's, and never becomes the person's own words. */
export function askAbout(about: AskedAbout | null) {
  talk.about.set(about);
  toTalk();
}
