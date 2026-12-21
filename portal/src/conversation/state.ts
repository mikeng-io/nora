import type { AskedAbout } from "../api/proposed";
import { store } from "../shell/store";

/** Whether the conversation is open beside the page, and what it was opened about. */
export const talk = {
  open: store(true),
  about: store<AskedAbout | null>(null),
};

export function askAbout(about: AskedAbout | null) {
  talk.about.set(about);
  talk.open.set(true);
  requestAnimationFrame(() => document.getElementById("say")?.focus({ preventScroll: true }));
}
