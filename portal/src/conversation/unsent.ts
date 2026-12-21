// What the person has written and Nora has not recorded yet. It is kept on the device under who
// wrote it, each message under a key of its own, so two open pages never write over each other.
import type { AskedAbout, Quoted } from "../api/proposed";
import { store } from "../shell/store";

/** Something said that no read has shown yet. Its id makes sending it twice the same as once. */
export type Waiting = {
  id: string; text: string; about: AskedAbout | null; quote: Quoted | null; at: number;
  /** When she took it: it leaves once a read shows it. One she would not take stays until its writer decides. */
  sent?: number; refused?: boolean;
};
type Unsent = { draft: string; waiting: Waiting[] };

const NONE: Unsent = { draft: "", waiting: [] };
/** A signed-in person whose name could not be read yet. What they write is kept for this visit only. */
const UNKNOWN = "?";
let author: string | null = UNKNOWN;

const device = (who: string) => (who === UNKNOWN ? sessionStorage : localStorage);
/** Everything the device keeps for a person begins with this, and goes with it at sign-out. */
const under = (who: string) => `nora/${who}/`;

/** A device that refuses storage still sends; it only cannot keep the text over a restart. */
function attempt<T>(work: () => T, otherwise: T): T {
  try {
    return work();
  } catch {
    return otherwise;
  }
}

function keep(name: string, value: string | null) {
  const who = author;
  if (who === null) return;
  attempt(() => (value ? device(who).setItem(under(who) + name, value) : device(who).removeItem(under(who) + name)), undefined);
}

function kept(who: string): Unsent {
  const held = attempt(() => Object.entries({ ...device(who) }) as [string, string][], []);
  const waiting = held.flatMap(([key, value]) => (key.startsWith(`${under(who)}said/`) ? attempt(() => [JSON.parse(value) as Waiting], []) : []));
  return { draft: attempt(() => device(who).getItem(`${under(who)}draft`), null) ?? "", waiting: waiting.sort((a, b) => a.at - b.at) };
}

/** A label is a title or a belief that Nora holds, and a quote is her words, so only which record or line it was stays on the device. */
const bare = (w: Waiting): Waiting => ({ ...w, about: w.about && { ...w.about, label: "" }, quote: w.quote && { ...w.quote, text: "" } });

export const unsent = store(kept(UNKNOWN));
const put = (waiting: Waiting[]) => unsent.set({ ...unsent.get(), waiting });
const change = (id: string, to: Partial<Waiting>) => put(unsent.get().waiting.map((w) => (w.id === id ? { ...w, ...to } : w)));

export const holdsText = (u: Unsent) => u.draft.trim() !== "" || u.waiting.some((w) => !w.sent);
/** Whose words these are now, so an answer that comes late is not given to somebody else. */
export const writer = () => author;

export function type(draft: string) {
  unsent.set({ ...unsent.get(), draft });
  keep("draft", draft);
}

export function say(text: string, about: AskedAbout | null, quote: Quoted | null = null) {
  const said: Waiting = { id: crypto.randomUUID(), text, about, quote, at: Date.now() };
  put([...unsent.get().waiting, said]);
  keep(`said/${said.id}`, JSON.stringify(bare(said)));
}

export function took(id: string) {
  change(id, { sent: Date.now() });
  keep(`said/${id}`, null);
}

export function refuse(id: string) {
  change(id, { refused: true });
  const said = unsent.get().waiting.find((w) => w.id === id);
  if (said) keep(`said/${id}`, JSON.stringify(bare(said)));
}

export function drop(...ids: string[]) {
  put(unsent.get().waiting.filter((w) => !ids.includes(w.id)));
  for (const id of ids) keep(`said/${id}`, null);
}

/** Who is signed in; null is nobody. Nobody is shown, or sends, what another person wrote on this device. */
export function writtenBy(person: string | null) {
  if (person === author) return;
  // What was written before the page knew who is here belongs to the person it turns out to be.
  const early = author === UNKNOWN ? unsent.get() : NONE;
  if (author === UNKNOWN) forget(UNKNOWN);
  author = person;
  if (person === null) return unsent.set(NONE);
  const held = kept(person);
  for (const w of early.waiting) if (!w.sent) keep(`said/${w.id}`, JSON.stringify(bare(w)));
  if (early.draft) keep("draft", early.draft);
  unsent.set({ draft: early.draft || held.draft, waiting: [...held.waiting, ...early.waiting] });
}

function forget(who: string) {
  attempt(() => Object.keys(device(who)).filter((key) => key.startsWith(under(who))).forEach((key) => device(who).removeItem(key)), undefined);
}

/** Signing out throws it all away, once the person has been told so. */
export function discard(person: string) {
  if (person === author) writtenBy(null);
  forget(person);
}

/** Something small a person keeps on this device alone, such as the ticks on a list. */
export const ownStorage = {
  getItem: (name: string) => (author ? device(author).getItem(under(author) + name) : null),
  setItem: (name: string, value: string) => keep(name, value),
  removeItem: (name: string) => keep(name, null),
};

// Another page of the same person wrote, sent or removed something: both show the same.
addEventListener("storage", (e) => {
  if (!author || author === UNKNOWN || (e.key !== null && !e.key.startsWith(under(author)))) return;
  const now = kept(author);
  const here = new Map(unsent.get().waiting.map((w) => [w.id, w]));
  unsent.set({ draft: now.draft, waiting: [...now.waiting.map((w) => (here.has(w.id) ? { ...here.get(w.id)!, ...(w.refused && { refused: true }) } : w)), ...unsent.get().waiting.filter((w) => w.sent)] });
});
