// What the graph's tests share: rows made in hours before one moment, somebody who answers for
// them, and something to draw them on.
import { newCache } from "../api/cache";
import { Refused, Unavailable } from "../api/client";
import { LINES, LINES_IN_ALL, type Holding, type Holdings, type HoldingsAsked, type HoldingWhole } from "../api/holdings";
import { weaver } from "./weave";

export const NOW = Date.parse("2026-05-10T12:00:00Z");
export const hours = (n: number) => new Date(NOW + n * 3_600_000).toISOString();
export const ann = { id: "ann", name: "Ann" }, ben = { id: "ben", name: "Ben" }, room = { id: "room", name: "Room" };

/** What has words of its own; the rest is only that it happened or was counted. */
const WORDED = ["message", "media"];
/** A row, said by somebody when it is an item, so many hours ago. */
export const row = (id: string, kind: Holding["kind"], form: string, ago: number, more: Partial<Holding> = {}): Holding => ({
  id, kind, form, ...(kind === "claim" || kind === "intention" || WORDED.includes(form) ? { text: `words of ${id}`, words: "sent" } : { text: null, words: "none" }), by: null, people: [ann, ben].filter((p) => p.id === more.by), room, at: hours(-ago), ended_at: null, due_at: null,
  reasoning: null, confidence: null, state: null, ending: null, lines: [], title: null, summary: null, attribute: null, value: null, of: null, attached: form === "media" ? [{ kind: "image", description: `words of ${id}`, picture: null }] : [], what: null, emoji: null, replies: null, reactions: null, written_at: hours(-ago), before: null, ...more,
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

/** Whoever answers for the rows as they were when asked, a few to a page, and what was asked: of the shape, of words and of single rows. */
const fresh = {
  page: 1_000, whole: true,
  /** How many rows come at once when they are asked for by name, and which are left out of an answer that says it is not whole. */
  gives: 50, lacks: [] as string[],
  /** How long an answer takes, in ms. */
  takes: 0,
  /** The unit of a row that is in another than the rest. */
  units: {} as Record<string, string>,
  /** The row that another is told as, by the id of the other. */
  instead: {} as Record<string, string>,
  /** What is not answered, by what is asked for. */
  silent: null as "shapes" | "words" | null,
  /** Whether every question is refused, or those of the shape alone from so many hours before on. */
  refuses: false, shut: Infinity,
  /** Which questions for the shape are not answered. */
  broken: null as ((asked: HoldingsAsked) => boolean) | null,
  /** How much longer an answer for the shape takes, in ms. */
  lag: null as ((asked: HoldingsAsked) => number) | null,
  /** Whether what is not answered says nothing at all, not even when it was tried. */
  silence: false,
  /** How often it was asked at once, now and at most. */
  out: 0, most: 0,
};
export const nora = {
  ...fresh, rows: [] as Holding[], shapes: [] as HoldingsAsked[], words: [] as string[][], ones: [] as string[],
  begin(rows: Holding[]) { Object.assign(nora, { ...fresh, rows, shapes: [], words: [], ones: [] }); },
};
const ok = <T>(payload: T) => ({ outcome: "ok" as const, when: hours(0), from: { source: "test", complete: true }, trace: null, scope: null, payload });
/** How many lines one page has room for. */
const ROOM = LINES_IN_ALL;
/** Some rows, from one on and so many at a time, without those that are left out. */
function answer(rows: Holding[], from: number, many: number, order = "at desc,id") {
  const items = rows.filter((r) => !nora.lacks.includes(r.id)), to = from + many;
  // What does not fit of the lines is left out, of the last rows first.
  let room = ROOM;
  const sent = items.slice(from, to).map((r) => { const lines = r.lines.slice(0, Math.min(LINES, room)); room -= lines.length; return { ...r, lines }; });
  const cut = items.slice(from, to).some((r, i) => r.lines.length > sent[i]!.lines.length);
  // By name there is no way to go on, so what does not fit is missing.
  const short = order === "ids" && to < items.length;
  return ok<Holdings | null>({ items: sent, order, complete: nora.whole && !cut && !short && items.length === rows.length, next_cursor: to < items.length && !short ? String(to) : null });
}
const away = () => { throw new Unavailable(nora.silence ? undefined : hours(0)); };
const unitOf = (r: Holding) => nora.units[r.id] ?? "unit";
const taking = async () => {
  if (nora.refuses) throw new Refused();
  nora.most = Math.max(nora.most, ++nora.out);
  if (nora.takes) await new Promise((go) => setTimeout(go, nora.takes));
  else await Promise.resolve();
  nora.out--;
};
export const answers = {
  async holdings(asked: HoldingsAsked) {
    nora.shapes.push(asked);
    const { rows } = nora;
    await taking();
    if (nora.lag) await new Promise((go) => setTimeout(go, nora.lag!(asked)));
    if ("until" in asked && NOW - Date.parse(asked.until!) >= nora.shut * 3_600_000) throw new Refused();
    if (nora.silent === "shapes" || nora.broken?.(asked)) return away();
    const all = rows.filter((r) => unitOf(r) === asked.unit && ("open" in asked ? r.state === "open" || (r.form === "situation" && r.state === "current") : r.at! > asked.since && (!asked.until || r.at! <= asked.until)))
      .sort((a, b) => ("open" in asked ? a.id.localeCompare(b.id) : b.at!.localeCompare(a.at!))).map((r): Holding => ({ ...r, text: null, words: "not_sent", title: null, summary: null, attribute: null, value: null, of: null, attached: [], emoji: null, replies: null, reactions: null }));
    return answer(all, Number(asked.cursor ?? 0), Math.min(asked.limit, nora.page));
  },
  async holdingWords(unit: string, ids: string[]) {
    nora.words.push(ids);
    const { rows } = nora;
    await taking();
    return nora.silent === "words" ? away() : answer(rows.filter((r) => unitOf(r) === unit && ids.includes(r.id)), 0, nora.gives, "ids");
  },
  async holding(id: string) {
    nora.ones.push(id);
    const { rows } = nora;
    await taking();
    if (nora.silent === "words") return away();
    const r = rows.find((o) => o.id === (nora.instead[id] ?? id));
    return ok<HoldingWhole | null>(r ? { ...r, lines: r.lines.slice(0, LINES), unit: unitOf(r), thread: r.id === "aim" ? "thread-of-aim" : null } : null);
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
