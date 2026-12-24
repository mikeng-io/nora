// A row in words: who or what it is from, how sure she is of it and what became of it.
import type { Holding } from "../api/holdings";
import { parts, t, type MessageKey } from "../i18n";
import { namesOf, useNames } from "../shell/people";
import { session } from "../shell/session";
import { called } from "../threads/called";
import { clock } from "../time";
import { zone } from "../zone";
import { NORA, type Knot } from "./model";

type Keys = Record<string, MessageKey | undefined>;
const WHAT: Keys = {
  message: "graph.what.said", edit: "graph.what.edited", removal: "graph.what.removed", reaction: "graph.what.reacted", media: "graph.what.shared", page: "graph.what.looked", post: "graph.what.shared",
  exchange: "graph.what.talk", object: "graph.what.named", guess: "graph.what.guesses",
};
/** What happened, when nobody is said to have done it: Nora may have, or it came from outside. */
const HAPPENED: Keys = { edit: "graph.what.edit", removal: "graph.what.removal", reaction: "graph.what.reaction" };
const KIND = { item: "graph.what.notice", aggregate: "graph.what.worked", claim: "graph.what.believes", intention: "graph.what.means" } as const satisfies Record<Holding["kind"], MessageKey>;
/** What stands for a row that has no words. Those at the first line never have any. */
const NEVER: Keys = { exchange: "graph.bare.talked", count: "graph.bare.count", object: "graph.bare.object", page: "graph.bare.page", post: "graph.bare.post", change: "graph.bare.change", reaction: "graph.bare.reaction", edit: "graph.bare.edit", removal: "graph.bare.removal" };
const NONE: Keys = { ...NEVER, message: "graph.bare.message", media: "graph.bare.media" };
const HOW: Keys = { told: "graph.how.told", deduced: "graph.how.deduced", induced: "graph.how.induced", abduced: "graph.how.abduced" };
const SURE = { high: "graph.sure.high", medium: "graph.sure.medium", low: "graph.sure.low" } as const satisfies Keys;
const WAS = { high: "graph.sure.wasHigh", medium: "graph.sure.wasMedium", low: "graph.sure.wasLow" } as const satisfies Keys;
const ENDED: Keys = { achieved: "outcome.achieved", dropped: "outcome.dropped", leaked: "outcome.leaked", ceased: "outcome.ceased", unknown: "outcome.unknown" };

/** Whether a belief was about something that is over: it is told as what she held then. */
const past = (r: Holding) => r.kind === "claim" && r.state === "settled";
/** What it is: a belief as it stands now, held, held at the time, or questioned by somebody and not yet weighed. */
export function whatOf(r: Holding): MessageKey {
  const form = r.form ?? "";
  if (r.kind === "claim" && r.state === "disputed") return "graph.what.questioned";
  if (past(r)) return form === "guess" ? "graph.what.guessed" : "graph.what.believed";
  if (r.kind === "intention") return r.state === "open" ? "graph.what.means" : "graph.what.meant";
  if (r.kind === "item" && r.by === null) return HAPPENED[form] ?? KIND.item;
  return (form === "message" && r.by === NORA ? "graph.what.noraSaid" : WHAT[form]) ?? KIND[r.kind];
}
const sure = (r: Holding): MessageKey | null => (r.state === "disputed" ? "graph.sure.questioned" : r.confidence && (past(r) ? WAS : SURE)[r.confidence]);

/** Whether a row may have words, as far as can be told before they are read. */
export const mayHaveWords = ({ form }: Holding) => !NEVER[form ?? ""];
/** Whether a row is a note of Nora's own, which has a name and says more below it. */
export const noted = ({ kind }: Holding) => kind === "claim" || kind === "intention";
/** The words of a row: what a note of hers is called, else its own, that they stay where they were said, what it is when it has none, or, until they were read, that they are to come. */
export function wordsOf({ row: r, read }: Knot): string {
  if (r.text) return noted(r) ? called(r)! : r.text;
  if (r.words === "direct_room") return t("graph.private");
  const none = (read ? NONE : NEVER)[r.form ?? ""];
  if (none === "graph.bare.talked" && !r.people.length) return t("graph.bare.talk");
  return none ? t(none, { names: namesOf(r.people, session.get().me?.person.id) }) : read ? t("threads.untitled") : "…";
}
/** Whether the words are somebody's own, to be shown as they were said. */
export const quoted = ({ row: r }: Knot) => !!r.text && r.form === "message";
export const saidOf = (k: Knot) => (quoted(k) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k));
/** The words of a row where they stand alone in the picture, so they say themselves that somebody questions them. */
export const labelOf = (k: Knot) => (k.read && k.row.state === "disputed" ? t("graph.questioned", { words: wordsOf(k) }) : saidOf(k));
/** The words of a row where they are read; they come in softly when they were still on their way. */
export const Words = ({ k }: { k: Knot }) => <span key={String(k.read || !mayHaveWords(k.row))} className="gwd">{saidOf(k)}</span>;

export function useRowWords() {
  const names = useNames();
  zone.use();
  /** Whoever said or did it, at the head of a sentence or inside one. */
  const who = (r: Holding, inside = false) => (r.by === NORA ? "Nora" : names(r.people.filter((p) => p.id === r.by), inside) || t(inside ? "graph.somebodyInside" : "graph.somebody"));
  return {
    who,
    /** What kind of thing it is and whose: "Mei said", "Nora believes". */
    what: (r: Holding) => t(whatOf(r), { name: who(r) }),
    when: (r: Holding) => [r.at && clock(r.at), r.room?.name].filter(Boolean).join(" · "),
    how: (r: Holding) => [HOW[r.reasoning ?? ""], sure(r)].flatMap((key) => (key ? [t(key)] : [])).join(t("join.sentences")),
    ended: (r: Holding) => (r.ending ? parts([t(ENDED[r.ending] ?? "outcome.unknown"), r.ended_at && clock(r.ended_at)]) : r.state === "open" && r.due_at ? t("graph.due", { time: clock(r.due_at) }) : past(r) && r.ended_at ? t("graph.until", { time: clock(r.ended_at) }) : null),
  };
}
