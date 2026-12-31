// What a replay tells: the matters Nora came to understand something about lately, each from what
// people said, over what she took from it, to what she means to do next.
import { mattersOf, NORA, type Graph, type Knot } from "../model";
import { aimOf, DEEP, wayTo } from "../story";

export type Chapter = {
  aim: Knot;
  /** What people said that it came from, the oldest first: less of it once one has seen how it goes. */
  said: Knot[];
  /** What she took from it. */
  belief: Knot;
  /** What she does about it next, on its day. */
  plan: Knot | null;
};
/** How many matters are told, how many messages of each, and how many days back one may lie. */
const MOST = 3, WORDS = 3, BACK = 10;
/** How many days ago she came to understand something at the latest for it to be news. */
const NEWS = 3;

/** What began it, what was said last, and between them whoever else had a word. */
function chosen(heard: Knot[], most: number): Knot[] {
  if (heard.length <= most) return heard;
  const picked = [heard[0]!, heard.at(-1)!], left = heard.slice(1, -1).reverse();
  while (picked.length < most) {
    const next = left.find((k) => !picked.some((p) => p.row.by === k.row.by)) ?? left[0]!;
    picked.push(next);
    left.splice(left.indexOf(next), 1);
  }
  return picked.sort((a, b) => a.t - b.t);
}

function chapterOf(aim: Knot, present: number): Chapter | null {
  const under = wayTo(aim, "before", 90, DEEP).knots;
  const beliefs = [...(aim.row.kind === "claim" ? [aim] : []), ...under.filter((k) => k.row.kind === "claim")];
  const belief = beliefs.sort((a, b) => b.t - a.t)[0];
  if (!belief || belief.t < present - NEWS) return null;
  // Words that stay in a direct room are not told, nor what turned out to have none; and one that only came after it is not what it came from.
  const words = under.filter((k) => k.row.form === "message" && k.row.by !== NORA && k.row.by !== null && k.row.words !== "direct_room" && k.row.room && !(k.read && !k.row.text) && k.t <= belief.t && k.t > present - BACK);
  const said = chosen([...words].sort((a, b) => a.t - b.t), WORDS);
  if (!said.length) return null;
  const next = [aim, ...aim.after.filter((l) => l.as === "serves" || l.as === "rests_on").map((l) => l.to)]
    .filter((k) => k.row.kind === "intention" && k.row.state === "open" && k.end !== null && k.end > present).sort((a, b) => a.end! - b.end!)[0];
  return { aim, said, belief, plan: next ?? null };
}

/** Told in the order she came to it. Where there are more, those that concern the most people. */
export function chaptersOf(g: Graph): Chapter[] {
  const all = mattersOf(g).map(aimOf).flatMap((k) => chapterOf(k, g.present) ?? []);
  return [...new Map(all.map((c) => [c.aim, c])).values()]
    .sort((a, b) => b.aim.row.people.length - a.aim.row.people.length || b.said.length - a.said.length || b.belief.t - a.belief.t)
    .slice(0, MOST).sort((a, b) => a.belief.t - b.belief.t)
    .map((c, i) => (i ? { ...c, said: chosen(c.said, WORDS - 1) } : c));
}
/** Everything whose words it needs. */
export const knotsOf = (chapters: readonly Chapter[]) => chapters.flatMap((c) => [...c.said, c.belief, ...(c.plan ? [c.plan] : [])]);
