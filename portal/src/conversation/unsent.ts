// What the person has written and Nora has not recorded yet. It is kept on the device under who
// wrote it, each message under a key of its own, so two open pages never write over each other.
import type { Answering, Carried } from "../api/messages";
import type { AskedAbout } from "../api/proposed";
import { onlyHere } from "../shell/onlyHere";
import { attempt, store } from "../shell/store";

/** Why a file cannot go: too large, it could not be read, nothing in it, not taken by Nora, or changed on its way. */
export type Fault = "large" | "unread" | "empty" | "refused" | "broken";
/** A file beside the words being typed. `held` is since when Nora has it; its bytes stay in the page where it was chosen. */
export type Chosen = Carried & { at: number; held?: number; fault?: Fault };

/** Something said that no read has shown yet. Its id makes sending it twice the same as once. */
export type Waiting = {
  id: string; text: string; about: AskedAbout | null; answers: Answering | null; at: number;
  /** In the order they were chosen. Nora has all of them already. */
  files?: Carried[];
  /** When she took it, and what the room calls it: it leaves once a read shows it. One she would not take, or not from them, stays until its writer decides. */
  sent?: number; line?: string; refused?: "rejected" | "denied";
  /** It was on its way to her at least once, so she may have it. And a try has ended without her answer. */
  tried?: boolean; unanswered?: boolean;
};
/** Nothing is written while it is not known who writes, so every word has an owner from its first letter. */
type Unsent = Subject & { who: string | null; draft: string; files: Chosen[]; waiting: Waiting[] };
/** What the words being typed are about, and which words of hers they answer. */
type Subject = Pick<Waiting, "about" | "answers">;
const NOTHING: Subject = { about: null, answers: null };

/** Everything the device keeps for a person begins with this, and goes with it at sign-out. */
const under = (who: string) => `nora/${who}/`;

/** A device that refuses storage still sends; it only cannot keep the text over a restart. */
function keep(name: string, value: string | null) {
  const { who } = unsent.get();
  if (who === null) return;
  attempt(() => (value ? localStorage.setItem(under(who) + name, value) : localStorage.removeItem(under(who) + name)), undefined);
}

/** The same in every page, also for two that were written in the same instant. */
const inOrder = (a: Waiting, b: Waiting) => a.at - b.at || (a.id < b.id ? -1 : 1);
/** A moment after the last of them, whatever the device's clock did in between. */
const after = (all: { at: number }[]) => Math.max(Date.now(), (all.at(-1)?.at ?? 0) + 1);

function kept(who: string): Unsent {
  const held = attempt(() => Object.entries({ ...localStorage }) as [string, string][], []);
  const all = <T>(of: string) => held.flatMap(([key, value]) => (key.startsWith(under(who) + of) ? attempt(() => [JSON.parse(value) as T], []) : []));
  const waiting = all<Waiting>("said/"), files = all<Chosen>("file/").sort((a, b) => a.at - b.at);
  const draft = attempt(() => localStorage.getItem(`${under(who)}draft`), null) ?? "";
  // It comes back with the words or the files it belongs to, and never alone.
  const subject = draft.trim() || files.length ? attempt(() => JSON.parse(localStorage.getItem(`${under(who)}subject`) ?? "null") as Subject | null, null) : null;
  return { who, draft, ...(subject ?? NOTHING), files, waiting: waiting.sort(inOrder) };
}

/** A label is a title or a belief that Nora holds, so only which record it was stays on the device. */
const bare = <T extends Subject>(w: T): T => ({ ...w, about: w.about && { ...w.about, label: "" } });

const NOBODY: Unsent = { who: null, draft: "", ...NOTHING, files: [], waiting: [] };
export const unsent = store(NOBODY);
// The words come back from the device, but not the bytes of a file, and what is being sent is not broken off.
onlyHere(() => unsent.get().files.length > 0 || unsent.get().waiting.some((w) => !w.sent && !w.refused));
const put = (waiting: Waiting[]) => unsent.set({ ...unsent.get(), waiting });
/** One queue for all open pages of a person: what the device keeps, whichever page wrote it, with what only this one knows. A refusal seen by any of them stands. */
function joined(who: string): Waiting[] {
  const all = new Map(unsent.get().waiting.map((w) => [w.id, w]));
  for (const w of kept(who).waiting) all.set(w.id, { ...w, ...all.get(w.id), ...(w.refused && { refused: w.refused }) });
  return [...all.values()].sort(inOrder);
}
const change = (id: string, to: Partial<Waiting>) => put(unsent.get().waiting.map((w) => (w.id === id ? { ...w, ...to } : w)));

export const holdsText = (u: Unsent) => u.draft.trim() !== "" || u.files.length > 0 || u.waiting.some((w) => !w.sent);

export function type(draft: string, answers = unsent.get().answers) {
  if (unsent.get().who === null) return;
  unsent.set({ ...unsent.get(), draft });
  // Kept first, so that another page which hears of the words finds what they are about.
  point({ answers });
  keep("draft", draft);
}

/** Puts words under those being typed already, for their writer to send or not. */
export const add = (words: string) => type([unsent.get().draft.trimEnd(), words].filter(Boolean).join("\n"));

/** Says what the words being typed are about, or which of hers they answer. */
export function point(to: Partial<Subject>) {
  const { about, answers } = { ...unsent.get(), ...to };
  unsent.set({ ...unsent.get(), about, answers });
  keep("subject", about || answers ? JSON.stringify(bare({ about, answers })) : null);
}

/** Puts files beside the words being typed, after those that are there. */
export function choose(files: Carried[]) {
  if (unsent.get().who === null) return;
  for (const file of files) {
    const all = unsent.get().files, chosen: Chosen = { ...file, at: after(all) };
    unsent.set({ ...unsent.get(), files: [...all, chosen] });
    keep(`file/${file.key}`, JSON.stringify(chosen));
  }
}

/** What became of a chosen file. One that was taken off meanwhile stays off. */
export function markFile(key: string, to: Partial<Pick<Chosen, "held" | "fault" | "type">>) {
  const files = unsent.get().files.map((f) => (f.key === key ? { ...f, ...to } : f)), file = files.find((f) => f.key === key);
  if (!file) return;
  unsent.set({ ...unsent.get(), files });
  keep(`file/${key}`, JSON.stringify(file));
}

export function takeOff(...keys: string[]) {
  unsent.set({ ...unsent.get(), files: unsent.get().files.filter((f) => !keys.includes(f.key)) });
  for (const key of keys) keep(`file/${key}`, null);
}

export function say(text: string, about: AskedAbout | null, answers: Answering | null = null, files: Carried[] = []) {
  const { who } = unsent.get();
  if (who === null) return;
  const waiting = joined(who);
  const said: Waiting = { id: crypto.randomUUID(), text, about, answers, at: after(waiting), ...(files.length && { files }) };
  put([...waiting, said]);
  keep(`said/${said.id}`, JSON.stringify(bare(said)));
}

/** The oldest message this person has still to send, in whichever open page it was written. This page holds it from now on, so what becomes of it is kept. */
export function oldest(who: string): Waiting | undefined {
  if (who !== unsent.get().who) return;
  put(joined(who));
  return unsent.get().waiting.find((w) => !w.sent && !w.refused);
}

export function took(id: string, line?: string) {
  change(id, { sent: Date.now(), ...(line && { line }) });
  keep(`said/${id}`, null);
}

/** What became of a message that is not taken yet, kept so that a reload knows it too. */
export function mark(id: string, to: Pick<Waiting, "refused" | "tried" | "unanswered">) {
  change(id, to);
  const said = unsent.get().waiting.find((w) => w.id === id);
  if (said) keep(`said/${id}`, JSON.stringify(bare(said)));
}

export const refuse = (id: string, refused: Waiting["refused"]) => mark(id, { refused });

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
  const { waiting, files, ...typed } = kept(who), still = new Set(waiting.map((w) => w.id)), here = unsent.get();
  // Its name is known only to the page where it was chosen.
  if (typed.about && typed.about.id === here.about?.id) typed.about = here.about;
  // What is being typed changes only with a word of it, or this page would lose what it points at before the first.
  const written = e.key === null || e.key === `${under(who)}draft` || (e.key === `${under(who)}subject` && !!typed.draft);
  unsent.set({ ...here, ...(written && typed), files, waiting: joined(who).filter((w) => w.sent || still.has(w.id)) });
});
