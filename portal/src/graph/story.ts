// How one thing came about, as the few rows that tell it: what was said first, what it added up to,
// what she took it to mean, what she set out to do, and what comes of that.
import type { Holding } from "../api/proposed";
import type { MessageKey } from "../i18n";
import { mattersOf, NORA, sooner, sureOf, type Graph, type Knot, type Link } from "./model";

export type Beat = { knot: Knot; says: MessageKey };
/** How many steps down a story reaches for what was said first. */
export const DEEP = 4;

/** The rows on the way to a row, nearest first, and the lines between them. */
export function wayTo(k: Knot, way: "before" | "after", most: number, deep = 6): { knots: Knot[]; links: Link[] } {
  const knots = [k], links: Link[] = [], depth = new Map([[k, 0]]);
  for (let i = 0; i < knots.length && links.length < most; i++) {
    const here = knots[i]!;
    if (depth.get(here)! >= deep) continue;
    for (const l of here[way]) {
      const next = way === "before" ? l.from : l.to;
      links.push(l);
      if (!depth.has(next)) (depth.set(next, depth.get(here)! + 1), knots.push(next));
    }
  }
  return { knots: knots.slice(1), links };
}

/** The matter a row led to, one that is open first; without one, the row itself is what the story is about. */
export function aimOf(k: Knot): Knot {
  if (k.row.kind === "intention") return k.before.find((l) => l.as === "serves")?.from ?? k;
  const led = wayTo(k, "after", 60).knots.filter((o) => o.row.kind === "intention");
  const found = led.find((o) => o.row.state === "open") ?? led[0];
  return found ? aimOf(found) : k;
}

const SEEN: Partial<Record<Holding["form"], MessageKey>> = {
  message: "graph.tells.said", photo: "graph.what.shared", page: "graph.what.shared", post: "graph.what.shared", reaction: "graph.what.reacted", notice: "graph.what.notice",
};
const heard = (k: Knot): MessageKey => {
  const { kind, form, state, reasoning, by } = k.row;
  if (kind === "aggregate") return "graph.tells.counted";
  if (kind === "claim") return state === "disputed" ? "graph.tells.questioned" : reasoning === "abduced" ? "graph.tells.guessed" : sureOf(k.row) === "high" ? "graph.tells.knew" : "graph.tells.took";
  if (kind === "intention") return state === "open" ? "graph.tells.means" : "graph.tells.meant";
  if (by === NORA) return form === "page" ? "graph.tells.looked" : "graph.tells.wrote";
  return SEEN[form] ?? "graph.tells.seen";
};

/** Whether its words stay where they were said, in a direct room. */
const silent = ({ row: { kind, by, room, text }, read }: Knot) => (read ? text === null : kind === "item" && by !== null && by !== NORA && room === null);

/** At most a dozen rows, in the order they came. They are chosen by what they are, before their words are read, so the same story is told each time. */
export function storyOf(k: Knot): Beat[] {
  const aim = aimOf(k);
  const under = wayTo(aim, "before", 90, DEEP).knots.filter((o) => !silent(o));
  const some = (n: number, is: (o: Knot) => boolean) => under.filter(is).slice(0, n);
  const words = under.filter((o) => o.row.form === "message" && o.row.by !== NORA);
  // The first words and the last ones tell more than three in a row from the middle.
  const said = [...words].sort((a, b) => a.t - b.t);
  const chosen = new Set(said.length > 3 ? [said[0]!, words[0]!, said.at(-1)!] : said);
  const before = [
    ...chosen, ...some(1, (o) => o.row.form === "count"), ...some(1, (o) => o.row.form === "page" && o.row.by === NORA),
    ...some(1, (o) => o.row.kind === "claim" && sureOf(o.row) === "high"), ...some(1, (o) => o.row.kind === "claim" && sureOf(o.row) !== "high"),
  ].sort((a, b) => a.t - b.t);
  const steps = aim.after.filter((l) => l.as === "serves" || (l.to.row.state === "open" && l.as === "rests_on")).map((l) => l.to).sort((a, b) => sooner(a.end, b.end));
  const ended = aim.after.find((l) => l.as === "closed_by")?.to;
  const next = steps.filter((o) => o.row.state === "open").slice(0, 3);
  return [
    ...before.map((knot) => ({ knot, says: heard(knot) })),
    { knot: aim, says: heard(aim) },
    ...next.map((knot, i): Beat => ({ knot, says: i ? "graph.tells.then" : "graph.tells.next" })),
    ...(next.length ? [] : steps.slice(0, 1).flatMap((o): Beat[] => { const did = o.after.find((l) => l.as === "closed_by")?.to; return did && !silent(did) ? [{ knot: did, says: heard(did) }] : []; })),
    ...(ended && !silent(ended) ? [{ knot: ended, says: "graph.tells.ended" } as Beat] : []),
  ];
}

/** The lines among some rows, and through a row that stands between two of them. */
export function linesAmong(knots: ReadonlySet<Knot>): { links: Link[]; between: Knot[] } {
  const links: Link[] = [], between = new Set<Knot>();
  for (const k of knots) {
    for (const l of k.before) {
      const through = knots.has(l.from) ? [] : l.from.before.filter((o) => knots.has(o.from));
      if (!knots.has(l.from) && !through.length) continue;
      links.push(l, ...through);
      if (through.length) between.add(l.from);
    }
  }
  return { links, between: [...between] };
}

/** What can be told, best first: what is open, soonest due first, then what was settled last. */
export function tellable(g: Graph): Knot[] {
  const ended = g.knots.filter((k) => k.row.ending === "achieved" && k.after.some((l) => l.as === "serves")).reverse();
  return [...mattersOf(g).filter((k) => storyOf(k).length > 3), ...ended.slice(0, 12)];
}
