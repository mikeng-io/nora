// What the person has written and Nora has not recorded yet. It is kept on the device under who
// wrote it, each message under a key of its own, so two open pages never write over each other.
import type { AskedAbout, Quoted } from "../api/proposed";
import { attempt, store } from "../shell/store";

/** Something said that no read has shown yet. Its id makes sending it twice the same as once. */
export type Waiting = {
  id: string; text: string; about: AskedAbout | null; quote: Quoted | null; at: number;
  /** When she took it, and what the room calls it: it leaves once a read shows it. One she would not take stays until its writer decides. */
  sent?: number; line?: string; refused?: boolean;
};
/** Nothing is written while it is not known who writes, so every word has an owner from its first letter. */
type Unsent = { who: string | null; draft: string; waiting: Waiting[] };

/** Everything the device keeps for a person begins with this, and goes with it at sign-out. */
const under = (who: string) => `nora/${who}/`;

/** A device that refuses storage still sends; it only cannot keep the text over a restart. */
function keep(name: string, value: string | null) {
  const { who } = unsent.get();
  if (who === null) return;
  attempt(() => (value ? localStorage.setItem(under(who) + name, value) : localStorage.removeItem(under(who) + name)), undefined);
}

function kept(who: string): Unsent {
  const held = attempt(() => Object.entries({ ...localStorage }) as [string, string][], []);
  const waiting = held.flatMap(([key, value]) => (key.startsWith(`${under(who)}said/`) ? attempt(() => [JSON.parse(value) as Waiting], []) : []));
  return { who, draft: attempt(() => localStorage.getItem(`${under(who)}draft`), null) ?? "", waiting: waiting.sort((a, b) => a.at - b.at) };
}

/** A label is a title or a belief that Nora holds, and a quote is her words, so only which record or line it was stays on the device. */
const bare = (w: Waiting): Waiting => ({ ...w, about: w.about && { ...w.about, label: "" }, quote: w.quote && { ...w.quote, text: "" } });

const NOBODY: Unsent = { who: null, draft: "", waiting: [] };
export const unsent = store(NOBODY);
const put = (waiting: Waiting[]) => unsent.set({ ...unsent.get(), waiting });
const change = (id: string, to: Partial<Waiting>) => put(unsent.get().waiting.map((w) => (w.id === id ? { ...w, ...to } : w)));

export const holdsText = (u: Unsent) => u.draft.trim() !== "" || u.waiting.some((w) => !w.sent);

export function type(draft: string) {
  if (unsent.get().who === null) return;
  unsent.set({ ...unsent.get(), draft });
  keep("draft", draft);
}

export function say(text: string, about: AskedAbout | null, quote: Quoted | null = null) {
  if (unsent.get().who === null) return;
  const { waiting } = unsent.get();
  // Said after the last one, whatever the device's clock did in between.
  const said: Waiting = { id: crypto.randomUUID(), text, about, quote, at: Math.max(Date.now(), (waiting.at(-1)?.at ?? 0) + 1) };
  put([...waiting, said]);
  keep(`said/${said.id}`, JSON.stringify(bare(said)));
}

/** The oldest message still to be sent, in whichever open page of this person it was written. */
export function oldest(): Waiting | undefined {
  const { who, waiting } = unsent.get();
  const all = new Map([...(who === null ? [] : kept(who).waiting), ...waiting].map((w) => [w.id, w]));
  return [...all.values()].filter((w) => !w.sent && !w.refused).sort((a, b) => a.at - b.at)[0];
}

export function took(id: string, line?: string) {
  change(id, { sent: Date.now(), ...(line && { line }) });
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
  if (person !== unsent.get().who) unsent.set(person === null ? NOBODY : kept(person));
}

/** Signing out throws it all away, once the person has been told so. */
export function discard(person: string) {
  if (person === unsent.get().who) writtenBy(null);
  attempt(() => Object.keys(localStorage).filter((key) => key.startsWith(under(person))).forEach((key) => localStorage.removeItem(key)), undefined);
}

/** Something small a person keeps on this device alone, such as the ticks on a list. */
export const ownStorage = {
  getItem: (name: string) => {
    const { who } = unsent.get();
    return who === null ? null : attempt(() => localStorage.getItem(under(who) + name), null);
  },
  setItem: (name: string, value: string) => keep(name, value),
  removeItem: (name: string) => keep(name, null),
};

// Another page of the same person wrote, sent or removed something: both show the same.
addEventListener("storage", (e) => {
  const { who } = unsent.get();
  if (who === null || (e.key !== null && !e.key.startsWith(under(who)))) return;
  const now = kept(who);
  const here = new Map(unsent.get().waiting.map((w) => [w.id, w]));
  unsent.set({ ...now, waiting: [...now.waiting.map((w) => (here.has(w.id) ? { ...here.get(w.id)!, ...(w.refused && { refused: true }) } : w)), ...unsent.get().waiting.filter((w) => w.sent)] });
});
