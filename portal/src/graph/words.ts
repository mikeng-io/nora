// A row in words: who or what it is from, how sure she is of it and what became of it.
import type { GraphRow } from "../api/proposed";
import { parts, t, type MessageKey } from "../i18n";
import { useNames } from "../shell/people";
import { clock } from "../time";
import { NORA } from "./model";

const WHAT: Record<GraphRow["form"], MessageKey> = {
  person: "graph.what.person", nora: "graph.what.nora", room: "graph.what.room", place: "graph.what.place", topic: "graph.what.topic", document: "graph.what.document",
  message: "graph.what.said", photo: "graph.what.shared", link: "graph.what.shared", reaction: "graph.what.reacted", movement: "graph.what.seen", lookup: "graph.what.looked", sent: "graph.what.said", notice: "graph.what.notice",
  exchange: "graph.what.worked", outing: "graph.what.worked", count: "graph.what.worked", deed: "graph.what.worked",
  fact: "graph.what.believes", trait: "graph.what.believes", guess: "graph.what.guesses", situation: "graph.what.believes", lesson: "graph.what.learned", culture: "graph.what.believes",
  achieve: "graph.what.means", maintain: "graph.what.means",
};
const HOW: Record<NonNullable<GraphRow["reasoning"]>, MessageKey> = { told: "graph.how.told", deduced: "graph.how.deduced", induced: "graph.how.induced", abduced: "graph.how.abduced" };
const SURE: Record<NonNullable<GraphRow["confidence"]>, MessageKey> = { high: "graph.sure.high", medium: "graph.sure.medium", low: "graph.sure.low" };
const ENDED: Record<NonNullable<GraphRow["ending"]>, MessageKey> = { achieved: "outcome.achieved", dropped: "outcome.dropped", leaked: "outcome.leaked", ceased: "outcome.ceased", unknown: "outcome.unknown" };

/** What words a row has: its own, or that they stay where they were said. */
export const wordsOf = (r: GraphRow): string => r.text ?? t(r.by?.id === NORA ? "graph.privateNora" : r.kind === "item" ? "graph.private" : "threads.untitled");
/** Whether the words are somebody's own, to be shown as they were said. */
export const quoted = (r: GraphRow) => !!r.text && r.kind === "item" && (r.form === "message" || r.form === "sent");

export function useRowWords() {
  const names = useNames();
  return {
    /** What kind of thing it is and whose: "Mei said", "Nora believes". */
    what: (r: GraphRow) => (r.form === "sent" ? t("graph.what.noraSaid") : r.kind === "intention" && r.state !== "open" ? t("graph.what.meant") : t(WHAT[r.form], r.by ? { name: names([r.by]) } : { name: "" })),
    when: (r: GraphRow) => [r.at && clock(r.at), r.room?.name].filter(Boolean).join(" · "),
    how: (r: GraphRow) => [r.reasoning && t(HOW[r.reasoning]), r.confidence && t(SURE[r.confidence])].filter(Boolean).join(t("join.sentences")),
    ended: (r: GraphRow) => (r.ending ? parts([t(ENDED[r.ending]), r.ended_at && clock(r.ended_at)]) : r.state === "open" && r.due_at ? t("graph.due", { time: clock(r.due_at) }) : null),
  };
}
