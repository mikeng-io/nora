// How one thing came about, as the few rows that tell it: what was said first, what it added up to,
// what she took it to mean, what she set out to do, and what comes of that.
import type { MessageKey } from "../i18n";
import type { Graph, Knot, Link } from "./model";

export type Beat = { knot: Knot; says: MessageKey };

const along = (l: Link) => l.as !== "about" && l.as !== "answers";

/** The rows on the way to a row, nearest first, and the lines between them. */
export function wayTo(k: Knot, way: "before" | "after", most: number, deep = 6): { knots: Knot[]; links: Link[] } {
  const knots = [k], links: Link[] = [], depth = new Map([[k, 0]]);
  for (let i = 0; i < knots.length && links.length < most; i++) {
    const here = knots[i]!;
    if (depth.get(here)! >= deep) continue;
    for (const l of here[way]) {
      if (!along(l)) continue;
      const next = way === "before" ? l.from : l.to;
      links.push(l);
      if (!depth.has(next)) (depth.set(next, depth.get(here)! + 1), knots.push(next));
    }
  }
  return { knots: knots.slice(1), links };
}

/** The intention a row led to, the open one first; without one, the row itself is what the story is about. */
export function aimOf(k: Knot): Knot {
  if (k.row.kind === "intention") return k.before.find((l) => l.as === "serves")?.from ?? k;
  const led = wayTo(k, "after", 60).knots.filter((o) => o.row.kind === "intention");
  const found = led.find((o) => o.row.state === "open") ?? led[0];
  return found && !(k.row.page?.kind === "thread") ? aimOf(found) : k;
}

const heard = (k: Knot): MessageKey => {
  const { kind, form, state, reasoning, confidence } = k.row;
  if (kind === "aggregate") return "graph.tells.counted";
  if (kind === "claim") return reasoning === "abduced" ? "graph.tells.guessed" : confidence === "high" ? "graph.tells.knew" : "graph.tells.took";
  if (kind === "intention") return state === "open" ? "graph.tells.means" : "graph.tells.meant";
  return form === "lookup" ? "graph.tells.looked" : form === "sent" ? "graph.tells.wrote" : form === "message" ? "graph.tells.said" : "graph.tells.seen";
};

/** At most nine rows, in the order they came. */
export function storyOf(k: Knot): Beat[] {
  const aim = aimOf(k);
  const under = wayTo(aim, "before", 90, 4).knots.filter((o) => o.row.text);
  const some = (n: number, is: (o: Knot) => boolean) => under.filter(is).slice(0, n);
  const words = under.filter((o) => o.row.form === "message");
  // The first words and the last ones tell more than three in a row from the middle.
  const said = [...words].sort((a, b) => a.t - b.t);
  const chosen = new Set(said.length > 3 ? [said[0]!, words[0]!, said.at(-1)!] : said);
  const before = [
    ...chosen, ...some(1, (o) => o.row.form === "count"), ...some(1, (o) => o.row.form === "lookup"),
    ...some(1, (o) => o.row.kind === "claim" && o.row.confidence === "high"), ...some(1, (o) => o.row.kind === "claim" && o.row.confidence !== "high"),
  ].sort((a, b) => a.t - b.t);
  const steps = aim.after.filter((l) => l.as === "serves" || (l.to.row.state === "open" && l.as === "rests_on")).map((l) => l.to).sort((a, b) => a.end - b.end);
  const ended = aim.after.find((l) => l.as === "closed_by")?.to;
  const next = steps.filter((o) => o.row.state === "open").slice(0, 3);
  return [
    ...before.map((knot) => ({ knot, says: heard(knot) })),
    { knot: aim, says: heard(aim) },
    ...next.map((knot, i): Beat => ({ knot, says: i ? "graph.tells.then" : "graph.tells.next" })),
    ...(next.length ? [] : steps.slice(0, 1).flatMap((o): Beat[] => { const did = o.after.find((l) => l.as === "closed_by")?.to; return did?.row.text ? [{ knot: did, says: heard(did) }] : []; })),
    ...(ended?.row.text ? [{ knot: ended, says: "graph.tells.ended" } as Beat] : []),
  ];
}

/** The lines among some rows, and through a row that stands between two of them. */
export function linesAmong(knots: ReadonlySet<Knot>): { links: Link[]; between: Knot[] } {
  const links: Link[] = [], between = new Set<Knot>();
  for (const k of knots) {
    for (const l of k.before) {
      if (!along(l)) continue;
      const through = knots.has(l.from) ? [] : l.from.before.filter((o) => along(o) && knots.has(o.from));
      if (!knots.has(l.from) && !through.length) continue;
      links.push(l, ...through);
      if (through.length) between.add(l.from);
    }
  }
  return { links, between: [...between] };
}

/** What can be told, best first: what is open, soonest due first, then what was settled last. */
export function tellable(g: Graph): Knot[] {
  const settled = g.knots.filter((k) => k.row.ending === "achieved" && k.after.some((l) => l.as === "serves")).reverse();
  return [...g.open.filter((k) => storyOf(k).length > 3), ...settled.slice(0, 12)];
}
