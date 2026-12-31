// What a replay tells: the matters Nora came to understand something about lately, each from what
// people said, over what she took from it, to what she means to do next or what came of it.
import { DAY, mattersOf, NORA, speaks, type Graph, type Knot } from "../model";
import { calendar } from "../../time";
import { aimOf, DEEP, wayTo } from "../story";

export type Chapter = {
  aim: Knot;
  /** What people said that it came from, the oldest first: less of it once one has seen how it goes. */
  said: Knot[];
  /** What she took from it; what she means to do itself, where she was simply asked. */
  belief: Knot;
  /** What comes of it and on which day: what she does next, or the matter itself, when it takes place or once it is over. */
  comes: { knot: Knot; on: number; over: boolean } | null;
};
/** How many matters are told, how many messages of each, and how many days back one may lie. */
const MOST = 3, WORDS = 3, BACK = 21;
/** How many days ago she wrote it at the latest for it to be news. */
const NEWS = 3;

/** The day she wrote a row as it stands; what says nothing of it was written when it happened. */
export function writtenOn({ row, zero, t }: Knot): number {
  const at = row.written_at ? (Date.parse(row.written_at) - zero) / DAY : NaN;
  return Number.isFinite(at) ? at : t;
}
/** The day a matter takes place, as Threads tells it; one that has only a day stands at noon of it. */
function takesPlace({ matter, zero }: Knot, present: number): number | null {
  const e = matter?.event, at = e?.since ? Date.parse(e.since) : e?.date ? calendar.instant(e.date) + DAY / 2 : NaN, on = (at - zero) / DAY;
  return on > present ? on : null;
}
const endedOn = (k: Knot, present: number) => ((k.row.state === "ended" || k.row.state === "settled") && k.end !== null && k.end <= present ? k.end : null);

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

/** What somebody said or sent in a shared room. What was said to Nora alone has no room, and is not told. */
const heardIn = ({ row }: Knot) => (row.form === "message" || row.form === "media") && row.by !== NORA && row.by !== null && row.words !== "direct_room" && !!row.room;

function chapterOf(aim: Knot, present: number): Chapter | null {
  const under = wayTo(aim, "before", 90, DEEP).knots;
  const beliefs = [aim, ...under].filter((k) => k.row.kind === "claim");
  const belief = beliefs.sort((a, b) => writtenOn(b) - writtenOn(a))[0] ?? aim;
  // What only came after it is not what it came from.
  const heard = under.filter((k) => heardIn(k) && k.t <= Math.max(belief.t, writtenOn(belief)) + 0.01 && k.t > present - BACK).sort((a, b) => a.t - b.t);
  // A picture or a voice message speaks where nobody wrote a word.
  const words = heard.filter((k) => k.row.form === "message" && !(k.read && !k.row.text));
  const said = chosen(words.length ? words : heard.filter((k) => !k.read || k.row.attached.length > 0), WORDS);
  if (!said.length) return null;
  const next = [aim, ...aim.after.filter((l) => l.as === "serves" || l.as === "rests_on").map((l) => l.to)]
    .filter((k) => k.row.kind === "intention" && k.row.state === "open" && k.end !== null && k.end > present).sort((a, b) => a.end! - b.end!)[0];
  const over = endedOn(aim, present), on = takesPlace(aim, present);
  const comes = next ? { knot: next, on: next.end!, over: false } : over !== null ? { knot: aim, on: over, over: true } : on !== null ? { knot: aim, on, over: false } : null;
  return { aim, said, belief, comes };
}

/** Told in the order she came to it. Where there are more, first what is of today, what concerns whoever looks, what still hangs or just ended, and what more people had a word in. */
export function chaptersOf(g: Graph): Chapter[] {
  const since = g.present - NEWS, me = g.lanes[0]?.by;
  const isNews = (k: Knot) => (k.row.kind === "claim" || k.row.kind === "intention") && speaks(k.row) && (writtenOn(k) > since || (endedOn(k, g.present) ?? -Infinity) > since);
  const aims = new Set([...mattersOf(g).filter((k) => [k, ...wayTo(k, "before", 90, DEEP).knots].some(isNews)), ...g.knots.filter(isNews)].map(aimOf));
  const weighs = ({ aim, said, belief, comes }: Chapter) => (writtenOn(belief) > g.present - 1 ? 2 : 0) + (aim.row.people.some((p) => p.id === me) ? 2 : 0) + (comes ? 2 : 0) + new Set(said.map((k) => k.row.by)).size;
  return [...aims].flatMap((k) => chapterOf(k, g.present) ?? [])
    .sort((a, b) => weighs(b) - weighs(a) || writtenOn(b.belief) - writtenOn(a.belief) || (a.aim.row.id < b.aim.row.id ? -1 : 1))
    .slice(0, MOST).sort((a, b) => writtenOn(a.belief) - writtenOn(b.belief))
    .map((c, i) => (i ? { ...c, said: chosen(c.said, WORDS - 1) } : c));
}
/** Everything whose words it needs. */
export const knotsOf = (chapters: readonly Chapter[]) => [...new Set(chapters.flatMap((c) => [...c.said, c.belief, ...(c.comes ? [c.comes.knot] : [])]))];
