import { describe, expect, test } from "vitest";
import type { Holding } from "../../api/holdings";
import { NORA } from "../model";
import { ann, ben, graphOf as woven, hours, line, row } from "../testing";
import { chaptersOf, knotsOf } from "./chapters";
import { filmOf } from "./film";
import { track } from "./paths";

/** The graph of some rows at the moment their hours count from. */
const graphOf = async (rows: Holding[]) => ({ ...(await woven(rows)), present: 0 });
const cat = { id: "cat", name: "Cat" };
/** A matter that so many messages of these people led to, by the hours since each. */
const matter = (id: string, said: [string, number][], believes: number, more: Partial<Holding> = {}): Holding[] => [
  ...said.map(([by, ago], i) => row(`${id}-said-${i}`, "item", "message", ago, { by, people: [ann, ben, cat].filter((p) => p.id === by) })),
  row(`${id}-belief`, "claim", "fact", believes, { confidence: "high", state: "current", lines: line("cites", ...said.map((_, i) => `${id}-said-${i}`)) }),
  row(`${id}-aim`, "intention", "achieve", believes - 0.5, { state: "open", people: [ann, ben], lines: line("rests_on", `${id}-belief`), ...more }),
  row(`${id}-step`, "intention", "achieve", believes - 0.6, { state: "open", people: [ann], due_at: hours(30), lines: line("serves", `${id}-aim`) }),
];
const ids = (chapters: ReturnType<typeof chaptersOf>) => chapters.map((c) => [c.said.map((k) => k.row.id), c.belief.row.id, c.plan?.row.id]);

describe("which matters are told", () => {
  test("a matter is what was said, what she took from it and what she does next", async () => {
    const g = await graphOf(matter("trip", [["ann", 9], ["ben", 8]], 6));
    expect(ids(chaptersOf(g))).toEqual([[["trip-said-0", "trip-said-1"], "trip-belief", "trip-step"]]);
  });
  test("of many messages it keeps the first, the last and somebody who is in neither", async () => {
    const g = await graphOf(matter("trip", [["ann", 40], ["ann", 30], ["cat", 25], ["ann", 20], ["ben", 10]], 6));
    expect(ids(chaptersOf(g))[0]![0]).toEqual(["trip-said-0", "trip-said-2", "trip-said-4"]);
  });
  test("words that stay in a direct room, and Nora's own, are never told", async () => {
    const rows = matter("trip", [["ann", 9], ["ben", 8], [NORA, 7]], 6).map((r) => (r.id === "trip-said-0" ? { ...r, words: "direct_room" as const, text: null, room: null } : r));
    expect(ids(chaptersOf(await graphOf(rows)))[0]![0]).toEqual(["trip-said-1"]);
    expect(chaptersOf(await graphOf(rows.filter((r) => r.id !== "trip-said-1")))).toEqual([]);
  });
  test("what she has known for long is no news", async () => {
    expect(chaptersOf(await graphOf(matter("trip", [["ann", 109], ["ben", 108]], 106)))).toEqual([]);
  });
  test("three at most, those that concern the most people, in the order she came to them", async () => {
    const rows = [["a", 30, [ann]], ["b", 20, [ann, ben]], ["c", 10, [ann, ben, cat]], ["d", 5, [ann, ben, cat]]].flatMap(([id, at, people]) => matter(id as string, [["ann", (at as number) + 2]], at as number, { people: people as never }));
    expect(chaptersOf(await graphOf(rows)).map((c) => c.belief.row.id)).toEqual(["b-belief", "c-belief", "d-belief"]);
  });
});

describe("the film of them", () => {
  const sewn = { wide: 6, rows: [6, 4], picture: null as unknown as HTMLCanvasElement };
  const make = async (shape = 1.75) => {
    const g = await graphOf([...matter("trip", [["ann", 59], ["ben", 50]], 40), ...matter("film", [["ben", 12], ["ann", 11]], 8)]), chapters = chaptersOf(g);
    return { g, chapters, film: filmOf(g, chapters, chapters.map(() => sewn), { shape, dark: false }) };
  };
  test("it stops at each belief and each plan, and at the end shows all of it by day", async () => {
    const { film, chapters } = await make();
    expect(film.stops.map((s) => s.says)).toEqual(["belief", "plan", "belief", "plan", "end"]);
    expect(film.stops.every((s, i, all) => s.from < s.at && (!i || s.from >= all[i - 1]!.at))).toBe(true);
    expect(film.at(film.stops[0]!.at)).toMatchObject({ night: 1, sewn: [{ front: 10 }, { front: 0 }] });
    expect(film.at(film.ends)).toMatchObject({ night: 0, light: 0, sewn: [{ front: 10 }, { front: 10 }] });
    expect(film.labels.filter((l) => l.kind === "said").map((l) => l.knot)).toEqual(chapters.flatMap((c) => c.said));
    expect(knotsOf(chapters)).toHaveLength(8);
  });
  test.each([0.5, 1, 1.75])("nothing jumps or is lost on a page of shape %s", async (shape) => {
    const { film } = await make(shape);
    let was = film.at(0);
    for (let t = 1 / 30; t < film.ends; t += 1 / 30) {
      const shot = film.at(t);
      expect([...shot.eye, ...shot.look, ...shot.needle, shot.light, ...shot.hers.flatMap((h) => [h.grown, h.glow])].every(Number.isFinite)).toBe(true);
      expect(Math.hypot(...shot.eye.map((v, i) => v - was.eye[i]!))).toBeLessThan(1.6);
      shot.hers.forEach((h, i) => expect(h.grown).toBeGreaterThanOrEqual(was.hers[i]!.grown));
      was = shot;
    }
  });
  test("the same rows are the same film", async () => {
    const [a, b] = [await make(), await make()];
    expect(JSON.stringify([a.film.yarn, a.film.hers, a.film.at(9)])).toBe(JSON.stringify([b.film.yarn, b.film.hers, b.film.at(9)]));
  });
  test("cloth is woven up to now, and further only where her words are", async () => {
    const { film } = await make();
    expect(film.cloth.hem[1]).toBeGreaterThan(Math.max(...film.words.map((w) => w.x + w.wide)));
    expect(Math.max(...film.yarn.flatMap((y) => y.points.map((p) => p[0])))).toBeLessThan(1.2);
  });
});

test("a value never goes beyond the moments it runs between", () => {
  const at = track([[0, 0], [1, 5], [2, 5], [3, -1]]);
  for (let t = 0; t < 3; t += 0.05) expect(at(t)[0]).toBeGreaterThan(-1 - 1e-9), expect(at(t)[0]).toBeLessThan(5 + 1e-9);
  expect(at(1.5)[0]).toBeCloseTo(5);
});
