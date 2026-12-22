// What the graph's tests share: rows made in hours before one moment, somebody who answers for
// them, and something to draw them on.
import type { Holding, Holdings, HoldingsAsked, HoldingWhole, Read } from "../api/proposed";
import { newCache } from "../api/cache";
import { weaver } from "./weave";

export const NOW = Date.parse("2026-05-10T12:00:00Z");
export const hours = (n: number) => new Date(NOW + n * 3_600_000).toISOString();
export const ann = { id: "ann", name: "Ann" }, ben = { id: "ben", name: "Ben" }, room = { id: "room", name: "Room" };

/** A row, said by somebody when it is an item, so many hours ago. */
export const row = (id: string, kind: Holding["kind"], form: Holding["form"], ago: number, more: Partial<Holding> = {}): Holding => ({
  id, kind, form, text: `words of ${id}`, by: null, people: [ann, ben].filter((p) => p.id === more.by), room, at: hours(-ago), ended_at: null, due_at: null,
  reasoning: null, confidence: null, state: null, ending: null, lines: [], ...more,
});
export const line = (type: Holding["lines"][number]["type"], ...to: string[]) => to.map((id) => ({ type, to: id }));

/** One matter, from what Ann asked to what Nora does next. */
export const matter = (): Holding[] => [
  row("asked", "item", "message", 9, { by: "ann" }), row("agreed", "item", "message", 8, { by: "ben" }),
  row("talk", "aggregate", "exchange", 7, { lines: line("cites", "asked", "agreed") }),
  row("belief", "claim", "fact", 6, { confidence: "high", state: "current", lines: line("cites", "talk") }),
  row("aim", "intention", "achieve", 5, { state: "open", lines: line("rests_on", "belief") }),
  row("step", "intention", "achieve", 4, { state: "open", due_at: hours(2), lines: line("serves", "aim") }),
];

/** The graph of some rows, as Ben has it, with their words. */
export async function graphOf(rows: Holding[], me = "ben") {
  const found = rows.map((r) => ({ row: r, unit: "unit" })), { graph, enter, weave } = weaver(NOW, me);
  await weave(found, { since: -90 }, true);
  for (const f of found) enter(f, true);
  return graph.get();
}

/** Whoever answers for the rows, a few to a page, and what was asked: of the shape, of words and of single rows. */
const fresh = {
  page: 1_000, whole: true,
  /** How many rows come at once when they are asked for by name, and which are left out of an answer that says it is not whole. */
  gives: 50, lacks: [] as string[],
  /** How long an answer takes, in ms. */
  takes: 0,
  /** The unit of a row that is in another than the rest. */
  units: {} as Record<string, string>,
  /** What is not answered, by what is asked for. */
  silent: null as "shapes" | "words" | null,
};
export const nora = {
  ...fresh, rows: [] as Holding[], shapes: [] as HoldingsAsked[], words: [] as string[][], ones: [] as string[],
  begin(rows: Holding[]) { Object.assign(nora, { ...fresh, rows, shapes: [], words: [], ones: [] }); },
};
const ok = <T>(payload: T): Read<T> => ({ outcome: "ok", when: hours(0), payload });
/** Some rows, from one on and so many at a time, without those that are left out. */
function answer(rows: Holding[], from: number, many: number): Read<Holdings> {
  const items = rows.filter((r) => !nora.lacks.includes(r.id)), to = from + many;
  return ok({ items: items.slice(from, to), order: "newest", complete: nora.whole && items.length === rows.length, next_cursor: to < items.length ? String(to) : null });
}
const away: Read<never> = { outcome: "unavailable", when: hours(0), payload: null };
const unitOf = (r: Holding) => nora.units[r.id] ?? "unit";
const taking = async () => { if (nora.takes) await new Promise((go) => setTimeout(go, nora.takes)); };
export const answers = {
  async holdings(asked: HoldingsAsked): Promise<Read<Holdings>> {
    nora.shapes.push(asked);
    await taking();
    if (nora.silent === "shapes") return away;
    const all = nora.rows.filter((r) => unitOf(r) === asked.unit && ("open" in asked ? r.state === "open" || (r.form === "situation" && r.state === "current") : r.at >= asked.since && (!asked.until || r.at < asked.until)))
      .sort((a, b) => b.at.localeCompare(a.at)).map((r) => ({ ...r, text: null }));
    return answer(all, Number(asked.cursor ?? 0), Math.min(asked.limit, nora.page));
  },
  async holdingWords(unit: string, ids: string[]): Promise<Read<Holdings>> {
    nora.words.push(ids);
    await taking();
    return nora.silent === "words" ? away : answer(nora.rows.filter((r) => unitOf(r) === unit && ids.includes(r.id)), 0, nora.gives);
  },
  async holding(id: string): Promise<Read<HoldingWhole>> {
    nora.ones.push(id);
    if (nora.silent === "words") return away;
    const r = nora.rows.find((o) => o.id === id);
    return ok(r ? { ...r, unit: unitOf(r), thread: r.id === "aim" ? "thread-of-aim" : null } : null) as Read<HoldingWhole>;
  },
};
/** Somebody's own memory of the page, who is in one room of each unit. */
export function memory(...units: string[]) {
  const client = newCache();
  client.setQueryData(["rooms"], { outcome: "ok", when: hours(0), payload: { items: (units.length ? units : ["unit"]).map((unit) => ({ ...room, unit })) } });
  return client;
}

/** The last numbers each uniform was given. */
export const given = new Map<string, number[]>();
/** The day from which each thing was drawn as woven, for what may be cut there. */
export const woven: number[] = [];
/** A drawing surface that draws nothing and takes only numbers that are numbers. */
export const surface = new Proxy({}, {
  get: (_, name: string) => (/^[A-Z\d_]+$/.test(name) ? 1 : (...args: unknown[]) => {
    if (name === "getUniformLocation") return args[1];
    if (name.startsWith("uniform") || name === "bufferData") {
      const numbers = args.slice(1).flatMap((a) => (typeof a === "number" ? [a] : ArrayBuffer.isView(a) || Array.isArray(a) ? [...(a as Float32Array)] : []));
      if (!numbers.every(Number.isFinite)) throw new Error(`${name} ${String(args[0])} was given ${numbers.find((n) => !Number.isFinite(n))}`);
      if (typeof args[0] === "string") given.set(args[0], numbers);
      if (args[0] === "span" && numbers[1]! > -1e6) woven.push(numbers[1]!);
    }
    return 1;
  }),
}) as never;
