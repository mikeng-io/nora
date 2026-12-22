import type { AskedAbout } from "../api/proposed";
import { store } from "../shell/store";

/** Whether the conversation is open beside the page, and what it was opened about. */
export const talk = {
  open: store(true),
  about: store<AskedAbout | null>(null),
};

/** Only a page that `refers` may offer to ask about something: its name is Nora's, and never becomes the person's own words. */
export function askAbout(about: AskedAbout | null) {
  talk.about.set(about);
  talk.open.set(true);
  requestAnimationFrame(() => document.getElementById("say")?.focus({ preventScroll: true }));
}
