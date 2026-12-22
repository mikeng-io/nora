// A row in words: who or what it is from, how sure she is of it and what became of it.
import type { Holding } from "../api/proposed";
import { parts, t, type MessageKey } from "../i18n";
import { useNames } from "../shell/people";
import { clock } from "../time";
import { NORA, type Knot } from "./model";

const WHAT: Record<Holding["form"], MessageKey> = {
  message: "graph.what.said", edit: "graph.what.edited", removal: "graph.what.removed", reaction: "graph.what.reacted",
  photo: "graph.what.shared", page: "graph.what.shared", post: "graph.what.shared", activity: "graph.what.did", movement: "graph.what.seen", notice: "graph.what.notice",
  exchange: "graph.what.worked", session: "graph.what.worked", count: "graph.what.worked", object: "graph.what.worked",
  stay: "graph.what.worked", trip: "graph.what.worked", place: "graph.what.worked", together: "graph.what.worked", outing: "graph.what.worked",
  fact: "graph.what.believes", trait: "graph.what.believes", guess: "graph.what.guesses", situation: "graph.what.believes",
  achieve: "graph.what.means", maintain: "graph.what.means",
};
const HOW: Record<NonNullable<Holding["reasoning"]>, MessageKey> = { told: "graph.how.told", deduced: "graph.how.deduced", induced: "graph.how.induced", abduced: "graph.how.abduced" };
const SURE: Record<NonNullable<Holding["confidence"]>, MessageKey> = { high: "graph.sure.high", medium: "graph.sure.medium", low: "graph.sure.low" };
const WAS: typeof SURE = { high: "graph.sure.wasHigh", medium: "graph.sure.wasMedium", low: "graph.sure.wasLow" };
/** Whether a belief was about something that is over: it is told as what she held then. */
const past = (r: Holding) => r.kind === "claim" && r.state === "settled";
/** What it is: a belief as it stands now, held, held at the time, or questioned by somebody and not yet weighed. */
function whatOf(r: Holding): MessageKey {
  if (r.kind === "claim") return r.state === "disputed" ? "graph.what.questioned" : !past(r) ? WHAT[r.form] : r.form === "guess" ? "graph.what.guessed" : "graph.what.believed";
  if (r.kind === "intention") return r.state === "open" ? "graph.what.means" : "graph.what.meant";
  if (r.by === NORA) return r.form === "page" ? "graph.what.looked" : "graph.what.noraSaid";
  return r.kind === "item" && r.by === null ? "graph.what.notice" : WHAT[r.form];
}
const sure = (r: Holding): MessageKey | null => (r.state === "disputed" ? "graph.sure.questioned" : r.confidence && (past(r) ? WAS : SURE)[r.confidence]);
const ENDED: Record<NonNullable<Holding["ending"]>, MessageKey> = { achieved: "outcome.achieved", dropped: "outcome.dropped", leaked: "outcome.leaked", ceased: "outcome.ceased", unknown: "outcome.unknown" };

/** The words of a row: its own, that they stay where they were said, or, until they were read, that they are to come. */
export const wordsOf = ({ row: r, read }: Knot): string => (!read ? "…" : r.text ?? t(r.kind === "item" ? "graph.private" : "threads.untitled"));
/** Whether the words are somebody's own, to be shown as they were said. */
export const quoted = ({ row: r }: Knot) => !!r.text && r.form === "message";
export const saidOf = (k: Knot) => (quoted(k) ? t("graph.quote", { words: k.row.text! }) : wordsOf(k));
/** The words of a row where they stand alone in the picture, so they say themselves that somebody questions them. */
export const labelOf = (k: Knot) => (k.read && k.row.state === "disputed" ? t("graph.questioned", { words: wordsOf(k) }) : saidOf(k));
/** The words of a row where they are read; they come in softly when they were still on their way. */
export const Words = ({ k }: { k: Knot }) => <span key={String(k.read)} className="gwd">{saidOf(k)}</span>;

export function useRowWords() {
  const names = useNames();
  return {
    /** What kind of thing it is and whose: "Mei said", "Nora believes". */
    what: (r: Holding) => t(whatOf(r), { name: names(r.people.filter((p) => p.id === r.by)) }),
    when: (r: Holding) => [clock(r.at), r.room?.name].filter(Boolean).join(" · "),
    how: (r: Holding) => [r.reasoning && HOW[r.reasoning], sure(r)].flatMap((key) => (key ? [t(key)] : [])).join(t("join.sentences")),
    ended: (r: Holding) => (r.ending ? parts([t(ENDED[r.ending]), r.ended_at && clock(r.ended_at)]) : r.state === "open" && r.due_at ? t("graph.due", { time: clock(r.due_at) }) : past(r) && r.ended_at ? t("graph.until", { time: clock(r.ended_at) }) : null),
  };
}
