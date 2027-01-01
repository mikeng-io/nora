import { describe, expect, test } from "vitest";
import type { ThreadItem } from "../../api/client";
import type { Holding } from "../../api/holdings";
import { NORA } from "../model";
import { ann, ben, graphOf as woven, hours, line, row } from "../testing";
import { chaptersOf, knotsOf } from "./chapters";
import { filmOf, type Worded } from "./film";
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
const ids = (chapters: ReturnType<typeof chaptersOf>) => chapters.map((c) => [c.said.map((k) => k.row.id), c.belief.row.id, c.comes?.knot.row.id]);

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
  test("a matter that has just ended is told with the day it ended, one without anything to come as it is", async () => {
    const rows = matter("trip", [["ann", 9], ["ben", 8]], 6).filter((r) => r.id !== "trip-step");
    expect(chaptersOf(await graphOf(rows))[0]!.comes).toBeNull();
    const ended = rows.map((r) => (r.id === "trip-aim" ? { ...r, state: "ended" as const, ending: "achieved" as const, ended_at: hours(-2) } : r));
    expect(chaptersOf(await graphOf(ended))[0]!.comes).toMatchObject({ on: -2 / 24, over: true, knot: { row: { id: "trip-aim" } } });
  });
  test("what she learned with no plan is told by itself, and hangs on the day it takes place", async () => {
    const rows = [row("said", "item", "message", 9, { by: "ann" }), row("belief", "claim", "situation", 6, { state: "current", lines: line("cites", "said") })];
    const g = await graphOf(rows);
    expect(chaptersOf(g)).toMatchObject([{ aim: { row: { id: "belief" } }, comes: null }]);
    g.of("belief")!.matter = { event: { since: hours(48) } } as ThreadItem;
    expect(chaptersOf(g)[0]!.comes).toMatchObject({ on: 2, over: false });
    g.of("belief")!.matter = { event: { since: hours(-48) } } as ThreadItem;
    expect(chaptersOf(g)[0]!.comes).toBeNull();
  });
  test("pictures and voices speak where nobody wrote a word", async () => {
    const rows = matter("trip", [["ann", 9], ["ben", 8]], 6), voice = [{ kind: "voice" as const, description: null, picture: null }];
    const some = rows.map((r) => (r.id === "trip-said-0" ? { ...r, text: null, attached: voice } : r));
    expect(ids(chaptersOf(await graphOf(some)))[0]![0]).toEqual(["trip-said-1"]);
    expect(ids(chaptersOf(await graphOf(some.map((r) => (r.id === "trip-said-1" ? { ...r, form: "media", text: null, attached: voice } : r)))))[0]![0]).toEqual(["trip-said-0", "trip-said-1"]);
  });
  test("what she wrote anew is news however old the matter is, and what is of today comes first", async () => {
    const old = matter("old", [["ann", 109], ["ben", 108]], 106);
    expect(chaptersOf(await graphOf(old.map((r) => (r.id === "old-belief" ? { ...r, written_at: hours(-50) } : r))))).toHaveLength(1);
    const rows = ["a", "b", "c", "d"].flatMap((id, i) => matter(id, [["ann", 62 - i * 2], ["ben", 61 - i * 2]], 60 - i * 2)).map((r) => (r.id === "a-belief" ? { ...r, written_at: hours(-1) } : r));
    expect(chaptersOf(await graphOf(rows)).map((c) => c.belief.row.id)).toEqual(["c-belief", "d-belief", "a-belief"]);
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
  const sewn: Worded = { now: { wide: 6, rows: [6, 4], picture: null as unknown as HTMLCanvasElement }, was: null, reads: 0 };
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
  test("what gave way is there first and is unpicked before the new words are sewn, and a plan that was moved hangs on its old day first", async () => {
    const g = await graphOf(matter("trip", [["ann", 9], ["ben", 8]], 6).map((r) => (r.id === "trip-step" ? { ...r, before: { title: null, summary: null, text: "", due_at: hours(78), written_at: hours(-7) } } : r))), chapters = chaptersOf(g);
    const film = filmOf(g, chapters, [{ now: sewn.now, was: { ...sewn.now, rows: [8] }, reads: 2 }], { shape: 1.75, dark: false }), both = (t: number) => film.at(t).sewn.map((s) => s.front);
    expect(both(0)).toEqual([8, 0]);
    expect(both(film.stops[0]!.at)).toEqual([0, 10]);
    for (let t = 0; t < film.ends; t += 1 / 30) { const [was, is] = both(t); expect(!was || !is).toBe(true); }
    const [first, then] = film.labels.filter((l) => l.kind === "plan");
    expect([first!.kind === "plan" && first!.moved, first!.kind === "plan" && first!.at[0]]).toEqual([true, 78 / 24 * film.cloth.day]);
    expect(then!.kind === "plan" && [then!.moved, then!.at[0], then!.from > first!.from]).toEqual([undefined, 30 / 24 * film.cloth.day, true]);
  });
  test("what was said within one minute lies apart, in its order", async () => {
    const g = await graphOf(matter("trip", [["ann", 9.02], ["ann", 9.01], ["ben", 9]], 6)), chapters = chaptersOf(g);
    const at = filmOf(g, chapters, [sewn], { shape: 1.75, dark: false }).labels.flatMap((l) => (l.kind === "said" ? [l.at[0]] : []));
    expect(at[1]! - at[0]!).toBeGreaterThan(1.2);
    expect(at[2]! - at[1]!).toBeGreaterThan(0.7);
    expect(at[2]).toBeCloseTo((-9 / 24) * 5);
  });
  test("a day takes more cloth where people talk all day long, and on a long way the eye rises rather than races", async () => {
    const talks = Array.from({ length: 40 }, (_, i) => row(`talk-${i}`, "aggregate", "exchange", i * 2 + 1, { people: [ann, ben] }));
    const g = await graphOf([...matter("trip", [["ann", 480], ["ben", 8]], 6), ...matter("film", [["ben", 400], ["ann", 7]], 5), ...talks]), chapters = chaptersOf(g), film = filmOf(g, chapters, chapters.map(() => sewn), { shape: 1.75, dark: false });
    expect(film.cloth.day).toBe(10);
    let was = film.at(0);
    for (let t = 1 / 30; t < film.ends; t += 1 / 30) { const shot = film.at(t); expect((Math.hypot(...shot.eye.map((v, i) => v - was.eye[i]!)) * 30) / shot.eye[1]).toBeLessThan(9); was = shot; }
  });
  test("a page that was left open for two days tells the same days", async () => {
    const days = async (open: number) => {
      const rows = matter("trip", [["ann", 9 - open], ["ben", 8 - open]], 6 - open).map((r) => (r.id === "trip-step" ? { ...r, due_at: hours(30 + open), before: { title: null, summary: null, text: "", due_at: hours(78 + open), written_at: hours(open - 7) } } : r));
      const g = { ...(await woven(rows)), present: open / 24 }, chapters = chaptersOf(g), film = filmOf(g, chapters, [sewn], { shape: 1.75, dark: false });
      return Array.from({ length: Math.floor(film.ends * 4) }, (_, i) => film.at(i / 4).day);
    };
    const [now, later] = [await days(0), await days(48)];
    expect(Math.max(...now)).toBeCloseTo(78 / 24);
    expect(later).toHaveLength(now.length);
    later.forEach((day, i) => expect(day).toBeCloseTo(now[i]!));
  });
  test("in a large group whoever looks and those who are heard have a lane, and the others fill the rest", async () => {
    const all = "abcdefgh".split("").map((id) => ({ id, name: id })), said = all.map((p, i) => row(`said-${p.id}`, "item", "message", 9 + i / 10, { by: p.id, people: [p] }));
    const g = await graphOf([...said, row("belief", "claim", "fact", 6, { confidence: "high", state: "current", lines: line("cites", "said-f", "said-g", "said-h") })]), chapters = chaptersOf(g);
    const lanes = filmOf(g, chapters, [sewn], { shape: 1.75, dark: false }).labels.flatMap((l) => (l.kind === "who" && l.from < 1 ? [l.id] : []));
    expect(lanes).toHaveLength(6);
    expect(lanes).toEqual(expect.arrayContaining(["f", "g", "h"]));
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
