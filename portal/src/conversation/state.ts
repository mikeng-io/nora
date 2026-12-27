import type { AskedAbout } from "../api/proposed";
import { store } from "../shell/store";
import { ownStorage, point, unsent } from "./unsent";

/** Where the menu stands beside the page with its words, and the conversation with it. On anything narrower that lies over the page. */
export const WIDE = "(min-width: 1100px)";
const wide = matchMedia(WIDE), roomy = matchMedia("(min-width: 1440px)");
/** What the map takes: its list, its days and its controls share what the menu and the conversation leave. */
const mapped = matchMedia("(min-width: 1280px)");
/** A page that needs more room than others: the map, or the control panel, whose tables take all of it. */
export type Roomy = "map" | "panel" | null;
let on: Roomy = null;
/** Whether the conversation has a place beside the page that is open. */
export const beside = store(wide.matches);
const KEPT = "talk", shown = store(false);

/** Whether the conversation is open, what it was opened about, and whether she wrote something in it that was not looked at. */
export const talk = {
  open: {
    ...shown,
    /** Beside a page it is a choice, which this device keeps for its person. */
    set(open: boolean) {
      if (beside.get()) ownStorage.setItem(KEPT, open ? "open" : "shut");
      shown.set(open);
    },
  },
  /** It belongs to the words being typed, and is kept with them. */
  about: { get: () => unsent.get().about, set: (about: AskedAbout | null) => point({ about }), use: () => unsent.use().about },
  wrote: store(false),
};

// A window that changes its shape closes what no longer fits beside the page, before it is drawn over it, and opens nothing.
const fit = () => {
  const fits = on !== "panel" && (on === "map" ? mapped : wide).matches;
  if (fits === beside.get()) return;
  beside.set(fits);
  if (!fits) shown.set(false);
};
for (const width of [wide, mapped]) width.addEventListener("change", fit);

/** Which page opens. Where only the page before had room for it, it closes, and is as it was left once another has. Over the control panel it opens only when it is asked for. */
export function besidePage(page: Roomy) {
  const fitted = beside.get();
  on = page;
  fit();
  if (page === "panel") shown.set(false);
  if (beside.get() && !fitted) asLeft();
}

/** As its person left it on this device, and until they choose, open only where there is plenty of room. It never begins over a page. */
export function asLeft() {
  const kept = ownStorage.getItem(KEPT);
  shown.set(beside.get() && (kept ? kept === "open" : roomy.matches));
}

/** Opens it with the cursor where one writes. */
export function toTalk() {
  talk.open.set(true);
  requestAnimationFrame(() => document.getElementById("say")?.focus({ preventScroll: true }));
}

/** The name of what is asked about is Nora's, and never becomes the person's own words. About nothing, it leaves what is being typed as it is. */
export function askAbout(about: AskedAbout | null) {
  if (about || !unsent.get().draft.trim()) talk.about.set(about);
  toTalk();
}
