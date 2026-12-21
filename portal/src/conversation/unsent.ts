import type { AskedAbout, Quoted } from "../api/proposed";
import { store } from "../shell/store";

/** Something the person said that Nora has not recorded yet. Its id makes sending it twice the same as once. */
export type Waiting = { id: string; text: string; about: AskedAbout | null; quote: Quoted | null; sent?: boolean };
type Unsent = { draft: string; waiting: Waiting[] };

const NONE: Unsent = { draft: "", waiting: [] };
const key = (person: string) => `nora-unsent-${person}`;
let author: string | null = null;

/** What the person has written and not sent. The device keeps it under who wrote it. */
export const unsent = store(NONE);
unsent.subscribe(() => author && keep(author));

export const holdsText = (u: Unsent) => u.draft.trim() !== "" || u.waiting.some((w) => !w.sent);

export function say(text: string, about: AskedAbout | null, quote: Quoted | null = null) {
  const u = unsent.get();
  unsent.set({ ...u, waiting: [...u.waiting, { id: crypto.randomUUID(), text, about, quote }] });
}

/** Who is signed in. Nobody is shown, or sends, what another person wrote on this device. */
export function writtenBy(person: string | null) {
  if (person === author) return;
  // What was typed before the page knew who is here belongs to the person it turns out to be.
  const typed = author ? NONE : unsent.get();
  const kept = person ? stored(person) : NONE;
  author = person;
  unsent.set({ draft: typed.draft || kept.draft, waiting: [...kept.waiting, ...typed.waiting] });
}

/** Signing out throws it away, once the person has been told so. */
export function discard(person: string) {
  if (person === author) writtenBy(null);
  localStorage.removeItem(key(person));
}

function stored(person: string): Unsent {
  try {
    return { ...NONE, ...(JSON.parse(localStorage.getItem(key(person)) ?? "{}") as Partial<Unsent>) };
  } catch {
    return NONE;
  }
}

/** A label is a title or a belief that Nora holds, and a quote is her words, so only which record or line it was stays on the device. */
function keep(person: string) {
  const u = unsent.get();
  const waiting = u.waiting.filter((w) => !w.sent).map((w) => ({ ...w, about: w.about && { ...w.about, label: "" }, quote: w.quote && { ...w.quote, text: "" } }));
  try {
    if (u.draft || waiting.length) localStorage.setItem(key(person), JSON.stringify({ draft: u.draft, waiting }));
    else localStorage.removeItem(key(person));
  } catch {
    // A device that refuses storage still sends; it only cannot keep the text over a restart.
  }
}
