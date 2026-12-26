// A row in words: who or what it is from, how sure she is of it and what became of it.
import type { Holding } from "../api/holdings";
import { parts, t, tn, type MessageKey } from "../i18n";
import { list, useNames } from "../shell/people";
import { clock, stretch } from "../time";
import { onlyLink, onlyShared, shortly } from "../conversation/lines";
import { called, threadName, width } from "../threads/called";
import { Linked } from "../threads/Linked";
import { sentName } from "../threads/sent";
import { zone } from "../zone";
import { NORA, type Knot } from "./model";

type Keys = Record<string, MessageKey | undefined>;
/** Whether words are read and not glanced at: set large they would fill the screen and hide what came with them. */
export const long = (words: string) => width(words) > 160 || undefined;
const WHAT: Keys = {
  message: "graph.what.said", edit: "graph.what.edited", removal: "graph.what.removed", reaction: "graph.what.reacted", media: "graph.what.shared", page: "graph.what.looked", post: "graph.what.posted",
  exchange: "graph.what.talk", count: "graph.what.count", guess: "graph.what.guesses",
};
/** What changed in the app, or what stands in it. */
const APP: Keys = { pinned: "graph.what.pinned", unpinned: "graph.what.unpinned", room: "graph.what.room", poll: "graph.what.poll", question: "graph.what.question" };
/** What happened, when nobody is said to have done it: Nora may have, or it came from outside. */
const HAPPENED: Keys = { edit: "graph.what.edit", removal: "graph.what.removal", reaction: "graph.what.reaction" };
const KIND = { item: "graph.what.notice", aggregate: "graph.what.worked", claim: "graph.what.believes", intention: "graph.what.means" } as const satisfies Record<Holding["kind"], MessageKey>;
/** What stands for a row whose words are not there: withheld, or none was given with a picture. */
const NONE: Keys = { exchange: "graph.bare.talk", page: "graph.bare.page", post: "graph.bare.post", edit: "graph.bare.message", removal: "graph.bare.removal", message: "graph.bare.message", media: "sent.image", change: "graph.bare.message" };
/** Whose words are somebody's own; a conversation has its name, or else its first words. */
const QUOTED = new Set(["message", "edit", "post", "exchange"]);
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
  if (r.what) return APP[r.what] ?? KIND[r.kind];
  if (r.kind === "item" && r.by === null) return HAPPENED[form] ?? KIND.item;
  return (form === "message" && r.by === NORA ? "graph.what.noraSaid" : WHAT[form]) ?? KIND[r.kind];
}
const sure = (r: Holding): MessageKey | null => (r.state === "disputed" ? "graph.sure.questioned" : r.confidence && (past(r) ? WAS : SURE)[r.confidence]);

/** How many messages of a conversation the viewer may see. */
const messagesOf = ({ lines }: Holding) => lines.filter((l) => l.type === "cites").length;
/** What a count found, as "3 replies and 2 reactions". */
const answers = ({ replies, reactions }: Holding) => list().format([!!replies && tn("graph.replies", replies), !!reactions && tn("graph.reactions", reactions)].filter((n) => n !== false));
/** Whether a row is a note of Nora's own, which has a name and says more below it. */
export const noted = ({ kind }: Holding) => kind === "claim" || kind === "intention";
/** Whether its words are what a picture shows, which nobody said. */
const depicted = (r: Holding) => !!r.text && r.attached.some((a) => a.description === r.text);
/** What came with a message where that says it all: it has no words, or only those of the picture. */
const thingsOf = (r: Holding) => (r.text && !depicted(r) ? "" : list().format(r.attached.map(sentName)));
/** Its words, short of what no one can read in a web address. */
const textOf = (r: Holding) => r.text && shortly(r.text);
/** The words of a row: what a note of hers is called, else its own or of what it is about, that they stay where they were said, what it is when it has none, or, until they were read, that they are to come. */
export function wordsOf({ row: r, read, matter }: Knot): string {
  if (!read) return matter ? threadName(matter) : "…";
  if (r.words === "direct_room") return t("graph.private");
  const thing = thingsOf(r), words = textOf(r)!;
  if (r.form === "reaction" && r.emoji) return thing ? t("graph.reactedThing", { emoji: r.emoji, thing }) : r.text ? t("graph.reactedTo", { emoji: r.emoji, words }) : t("graph.reacted", { emoji: r.emoji });
  if (r.form === "count" && answers(r)) return thing ? t("graph.countThing", { answers: answers(r), thing }) : r.text ? t("graph.countTo", { answers: answers(r), words }) : t("graph.count", { answers: answers(r) });
  return (noted(r) ? r.text && called(r) : r.title ?? (thing || words)) ?? t(NONE[r.form ?? ""] ?? "threads.untitled");
}
/** Whether something that happened turned out to say nothing, such as a card without words: then a list has no line for it. */
export const mute = ({ row: r, read }: Knot) => read && r.kind === "item" && r.words !== "direct_room" && !r.emoji && !r.attached.length && (!r.text || r.text.trim() === "[embed]");
/** Whether the words are somebody's own, to be shown as they were said. */
export const quoted = ({ row: r, read }: Knot) => read && !!r.text && !r.title && !depicted(r) && !onlyLink(r.text) && !onlyShared(r.text) && (QUOTED.has(r.form ?? "") || r.what === "pinned" || r.what === "unpinned");
export const saidOf = (k: Knot) => (quoted(k) ? t("graph.quote", { words: textOf(k.row)! }) : wordsOf(k));
/** The words of a row where they stand alone in the picture, so they say themselves that somebody questions them. */
export const labelOf = (k: Knot) => (k.read && k.row.state === "disputed" ? t("graph.questioned", { words: wordsOf(k) }) : saidOf(k));
/** The words of a row where they are read, with the web addresses in them as `links` where one can press them; they come in softly when they were still on their way. */
export function Words({ k, links }: { k: Knot; links?: boolean }) {
  const { text } = k.row, linked = links && k.read && !!text && k.row.form === "message" && !depicted(k.row);
  const [before, after] = quoted(k) ? t("graph.quote", { words: "\0" }).split("\0") : ["", ""];
  return <span key={String(k.read)} className="gwd">{linked ? <>{before}<Linked text={text} />{after}</> : saidOf(k)}</span>;
}

export function useRowWords() {
  const names = useNames();
  zone.use();
  /** Whoever said or did it, at the head of a sentence or inside one. */
  const who = (r: Holding, inside = false) => (r.by === NORA ? "Nora" : names(r.people.filter((p) => p.id === r.by), inside) || t(inside ? "graph.somebodyInside" : "graph.somebody"));
  return {
    who,
    /** What kind of thing it is and whose: "Mei said", "Nora believes". */
    what: (r: Holding) => (r.form === "exchange" && messagesOf(r) ? tn("graph.what.talkOf", messagesOf(r)) : t(whatOf(r), { name: who(r) })),
    when: (r: Holding) => [r.at && clock(r.at), r.room?.name].filter(Boolean).join(" · "),
    /** How many messages a conversation had, and from when to when, as far as they were read. */
    talked: ({ row: r, before }: Knot) => {
      const said = before.flatMap((l) => (l.as === "cites" && l.from.row.at ? [l.from.row.at] : [])).sort(), many = messagesOf(r);
      return parts([many > 0 && tn("graph.messages", many), r.at && stretch(said[0] ?? r.at, said.at(-1) ?? r.at)]);
    },
    sure: (r: Holding) => { const key = sure(r); return key && t(key); },
    how: (r: Holding) => [HOW[r.reasoning ?? ""], sure(r)].flatMap((key) => (key ? [t(key)] : [])).join(t("join.sentences")),
    ended: (r: Holding) => (r.ending ? parts([t(ENDED[r.ending] ?? "outcome.unknown"), r.ended_at && clock(r.ended_at)]) : r.state === "open" && r.due_at ? t("graph.due", { time: clock(r.due_at) }) : past(r) && r.ended_at ? t("graph.until", { time: clock(r.ended_at) }) : null),
  };
}
