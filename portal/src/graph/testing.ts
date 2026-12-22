// What the graph's tests share: rows made in hours before one moment, and something to draw them on.
import type { GraphRow } from "../api/proposed";

export const NOW = Date.parse("2026-05-10T12:00:00Z");
export const hours = (n: number) => new Date(NOW + n * 3_600_000).toISOString();
export const ann = { id: "ann", name: "Ann" }, ben = { id: "ben", name: "Ben" }, nora = { id: "nora", name: "Nora" };

export const row = (id: string, kind: GraphRow["kind"], form: GraphRow["form"], ago: number | null, more: Partial<GraphRow> = {}): GraphRow => ({
  id, kind, form, text: `words of ${id}`, by: null, room: null, at: ago === null ? null : hours(-ago), ended_at: null, due_at: null,
  reasoning: null, confidence: null, state: null, ending: null, page: null, lines: [], ...more,
});

/** One matter, from what Ann asked to what Nora does next. */
export const matter = (): GraphRow[] => [
  row("asked", "item", "message", 9, { by: ann }), row("agreed", "item", "message", 8, { by: ben, lines: [{ to: "asked", as: "answers" }] }),
  row("talk", "aggregate", "exchange", 7, { lines: [{ to: "asked", as: "cites" }, { to: "agreed", as: "cites" }, { to: "unseen", as: "cites" }] }),
  row("belief", "claim", "situation", 6, { confidence: "high", state: "current", lines: [{ to: "talk", as: "cites" }] }),
  row("aim", "intention", "achieve", 5, { state: "open", page: { kind: "thread", id: "aim" }, lines: [{ to: "belief", as: "rests_on" }] }),
  row("step", "intention", "achieve", 4, { state: "open", due_at: hours(2), lines: [{ to: "aim", as: "serves" }] }),
];

/** The last numbers each uniform was given. */
export const given = new Map<string, number[]>();
/** A drawing surface that draws nothing and takes only numbers that are numbers. */
export const surface = new Proxy({}, {
  get: (_, name: string) => (/^[A-Z\d_]+$/.test(name) ? 1 : (...args: unknown[]) => {
    if (name === "getUniformLocation") return args[1];
    if (name.startsWith("uniform") || name === "bufferData") {
      const numbers = args.slice(1).flatMap((a) => (typeof a === "number" ? [a] : ArrayBuffer.isView(a) || Array.isArray(a) ? [...(a as Float32Array)] : []));
      if (!numbers.every(Number.isFinite)) throw new Error(`${name} ${String(args[0])} was given ${numbers.find((n) => !Number.isFinite(n))}`);
      if (typeof args[0] === "string") given.set(args[0], numbers);
    }
    return 1;
  }),
}) as never;
