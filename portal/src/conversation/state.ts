import { refers } from "../api/messages";
import type { AskedAbout } from "../api/proposed";
import { store } from "../shell/store";
import { type, unsent } from "./unsent";

/** Whether the conversation is open beside the page, and what it was opened about. */
export const talk = {
  open: store(true),
  about: store<AskedAbout | null>(null),
};

/** Sets what the next message is about. Where a message cannot carry that, its name goes into the words, for its writer to see and change. */
export function pointAt(about: AskedAbout) {
  if (refers) talk.about.set(about);
  else if (about.label) type(`${unsent.get().draft.trimEnd()} “${about.label}” `.trimStart());
}

export function askAbout(about: AskedAbout | null) {
  if (about) pointAt(about);
  else talk.about.set(null);
  talk.open.set(true);
  requestAnimationFrame(() => document.getElementById("say")?.focus({ preventScroll: true }));
}
