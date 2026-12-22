import { onlineManager, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Holding } from "../api/proposed";
import { graphQuery, SLICES, WINDOW, type Held } from "./holdings";
import { lineSize } from "./loom";
import type { Knot } from "./model";
import { hours, line, matter, memory, nora, NOW, row } from "./testing";
import { wordsOf } from "./words";

vi.mock("../now", () => ({ nowMs: () => Date.now(), now: () => new Date(), pace: () => 1 }));
vi.mock("../api/proposed", async () => ({ proposed: (await import("./testing")).answers }));

// Reads wait until it is known who is signed in.
beforeEach(() => { vi.useFakeTimers({ now: NOW }); onlineManager.setOnline(true); });
afterEach(() => { left.splice(0).forEach((leave) => leave()); vi.useRealTimers(); });
const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms);
const left: (() => void)[] = [];

/** Somebody opens the page and looks. */
async function look(client = memory(), me = "ben") {
  const page = new QueryObserver(client, graphQuery(me)), leave = page.subscribe(() => {});
  left.push(leave);
  await pass(1);
  return { client, page, leave, held: page.getCurrentResult().data! };
}
const ids = (knots: Iterable<Knot>) => [...knots].map((k) => k.row.id);
const asked = () => nora.words.flat();
const day = (n: number) => 24 * n;
const said = (id: string, days: number, more: Partial<Holding> = {}) => row(id, "item", "message", day(days), { by: "ann", ...more });

test("the slices follow each other without a gap or a row that comes twice, however few a page holds", async () => {
  // One at every border, and one just before and after it.
  const edges = Array.from({ length: SLICES + 1 }, (_, i) => (WINDOW / SLICES) * i);
  const all = edges.flatMap((at) => [said(`on ${at}`, at), said(`before ${at}`, at + 0.001), said(`after ${at}`, Math.max(0, at - 0.001))]);
  nora.begin(all);
  nora.page = 2;
  const { held } = await look();
  const there = ids(held.graph.get().knots);
  expect(there.toSorted()).toEqual(all.map((r) => r.id).filter((id) => id !== `before ${WINDOW}`).toSorted());
  const slices = nora.shapes.flatMap((a) => ("since" in a && a.cursor === null && a.limit > 1 ? [a] : [])).sort((a, b) => a.since.localeCompare(b.since));
  expect(slices.map((a) => a.until)).toEqual([...slices.slice(1).map((a) => a.since), undefined]);
  expect(slices[0]!.since).toBe(hours(-day(WINDOW)));
});

test("nothing is shown of a picture that could not be read whole", async () => {
  nora.begin(matter());
  nora.silent = "shapes";
  const { page } = await look();
  expect(page.getCurrentResult()).toMatchObject({ data: undefined, isError: true });
});

test("what is still open is there however old it is, and what it rests on is read when it is opened", async () => {
  const old = matter().map((r) => ({ ...r, at: new Date(Date.parse(r.at) - day(300) * 3_600_000).toISOString() }));
  nora.begin([...old, said("today", 0.1)]);
  const { held } = await look();
  const { knots, going, of } = held.graph.get();
  expect(ids(knots)).toEqual(["aim", "step", "today"]);
  expect(ids(going)).toEqual(["aim", "step"]);
  await held.follow(of("aim")!, 4);
  expect(ids(of("aim")!.before.map((l) => l.from))).toEqual(["belief"]);
  expect(ids(of("talk")!.before.map((l) => l.from))).toEqual(["asked", "agreed"]);
  expect(held.graph.get().knots).toBe(knots);
});

test("older rows join at the far end, and nothing that was there moves", async () => {
  const cleo = { id: "cleo", name: "Cleo" };
  const early = [said("early", 100), row("hers", "item", "message", day(95), { by: "cleo", people: [cleo] }), row("their plan", "claim", "situation", day(94), { state: "settled", people: [cleo], lines: line("cites", "hers") })];
  nora.begin([...matter(), said("first", 80), row("recalls", "claim", "fact", day(70), { state: "current", people: [cleo], lines: line("cites", "early") }), ...early]);
  const { held } = await look();
  const was = held.graph.get(), places = was.knots.map((k) => ({ k, at: [k.t, k.y, k.z] })), lines = was.layers[1];
  held.earlier(-20);
  await pass(1);
  expect(held.graph.get()).toBe(was);
  held.earlier(-75);
  await pass(1);
  const now = held.graph.get();
  expect(ids(now.knots)).toEqual(["early", "hers", "their plan", "first", "recalls", "asked", "agreed", "talk", "belief", "aim", "step"]);
  for (const { k, at } of places) expect([now.of(k.row.id), [k.t, k.y, k.z]]).toEqual([k, at]);
  expect(now.lanes).toBe(was.lanes);
  expect(now.lanes.map((l) => l.by)).toEqual(["ben", "ann", null, "nora"]);
  expect(Math.floor(now.of("hers")!.z)).toBe(2);
  // What was drawn is not even drawn anew, and the line between the two parts comes with the older one.
  expect(now.layers[1]).toBe(lines);
  expect(ids(now.of("recalls")!.before.map((l) => l.from))).toEqual(["early"]);
  expect(now.layers[2]!.marks.length).toBe((lines!.marks.length / 6) * 3);
  expect(now.layers[2]!.lines.length).toBe(2 * lineSize);
});

test("it goes back a year at most, a part at a time, and asks once whether there is anything before", async () => {
  nora.begin([said("today", 0.1), said("old", 200), said("older", 355), said("too old", 400)]);
  const { held } = await look();
  expect(held.graph.get().since).toBe(-WINDOW);
  held.earlier(-1_000);
  await pass(1);
  expect(ids(held.graph.get().knots)).toEqual(["older", "old", "today"]);
  nora.begin([said("today", 0.1)]);
  const { held: young } = await look();
  const shapes = nora.shapes.length;
  young.earlier(-1_000);
  await pass(1);
  expect(nora.shapes.length).toBe(shapes);
});

test("no row is asked for its words twice, nor more of them at a time than may be", async () => {
  nora.begin([...Array.from({ length: 130 }, (_, i) => said(`said-${i}`, i / 4)), ...Array.from({ length: 70 }, (_, i) => row(`held-${i}`, "claim", "fact", i, { state: "current" }))]);
  const { held } = await look();
  const { knots } = held.graph.get();
  nora.takes = 100;
  held.say(knots.slice(0, 80), false);
  held.say(knots.slice(40, 120));
  held.say(knots.slice(20, 110), false);
  // While the first answers are on their way, and once they came.
  await pass(50);
  held.say(knots.slice(0, 120));
  await pass(1_000);
  held.say(knots);
  held.say(knots, false);
  await pass(1_000);
  expect(asked().toSorted()).toEqual(ids(knots).toSorted());
  expect(Math.max(...nora.words.map((w) => w.length))).toBe(50);
  expect(nora.words.length).toBeLessThanOrEqual(6);
});

test("words that are not there yet are not taken for words that stay in a direct room", async () => {
  nora.begin([row("private", "item", "message", 3, { by: "ann", room: null, text: null })]);
  const { held } = await look();
  const k = held.graph.get().of("private")!;
  expect(wordsOf(k)).toBe("…");
  held.say([k]);
  await pass(50);
  expect(wordsOf(k)).toMatch(/private/);
});

test("a row that may not be seen any more leaves no trace, and nobody asks for it again", async () => {
  nora.begin(matter());
  const { held } = await look();
  await pass(50);
  nora.rows = nora.rows.filter((r) => r.id !== "talk");
  const before = held.graph.get();
  held.say(before.knots);
  await pass(50);
  const now = held.graph.get();
  expect(now.of("talk")).toBeUndefined();
  expect(ids(now.knots)).toEqual(["asked", "agreed", "belief", "aim", "step"]);
  expect(now.of("belief")!.row.lines).toEqual([]);
  expect([...now.of("belief")!.before, ...now.of("asked")!.after]).toEqual([]);
  expect(now.layers[1]!.lines.length).toBeLessThan(before.layers[1]!.lines.length);
  const count = asked().length;
  await held.follow(now.of("belief")!, 2);
  expect(await held.one("talk")).toBeNull();
  expect([asked().length, nora.ones]).toEqual([count, []]);
});

test("a read that fails is said to, and asked again after a while, but only while somebody looks", async () => {
  nora.begin(matter());
  const { held, leave } = await look();
  nora.silent = "words";
  await pass(100);
  expect([held.trouble.get(), nora.words.length]).toEqual([1, 1]);
  nora.silent = null;
  await pass(5_000);
  expect(held.trouble.get()).toBe(0);
  expect(held.graph.get().of("belief")!.read).toBe(true);
  nora.silent = "words";
  held.say(held.graph.get().knots);
  await pass(100);
  leave();
  const count = nora.words.length;
  await pass(60_000);
  expect(nora.words.length).toBeLessThanOrEqual(count + 1);
});

test("who comes back has what was read at once, and asks only for what is new and what became of what was open", async () => {
  nora.begin(matter());
  const { client, leave, held } = await look();
  held.say(held.graph.get().knots);
  await pass(100);
  const place = held.graph.get().of("aim")!, at = [place.t, place.y, place.z];
  leave();
  await pass(3_600_000);
  nora.rows = [...nora.rows.map((r): Holding => (r.id === "aim" ? { ...r, state: "ended", ending: "achieved", ended_at: hours(0.8), lines: [...r.lines, ...line("closed_by", "thanks")] } : r)), row("thanks", "item", "message", -0.8, { by: "ann" })];
  Object.assign(nora, { shapes: [], words: [] });
  const again = new QueryObserver(client, graphQuery("ben"));
  expect(again.getCurrentResult().data).toBe(held);
  left.push(again.subscribe(() => {}));
  await pass(50);
  expect(nora.shapes.map((a) => ("since" in a ? a.since : "open"))).toEqual([hours(-1), "open"]);
  expect(nora.words[0]).toEqual(["aim"]);
  const now = held.graph.get();
  expect(now.of("aim")).toBe(place);
  expect([place.t, place.y, place.z]).toEqual(at);
  expect(place.row).toMatchObject({ ending: "achieved", text: "words of aim" });
  expect(now.of("step")!.row.text).toBe("words of step");
  expect(ids(place.after.map((l) => l.to))).toEqual(["step", "thanks"]);
  expect(ids(now.knots).at(-1)).toBe("thanks");
  expect(now.present).toBeCloseTo(1 / 24, 3);
});

test("nothing one person read is there for the next, nor kept on the device", async () => {
  nora.begin(matter());
  const first = await look();
  first.held.say(first.held.graph.get().knots);
  await pass(100);
  first.leave();
  nora.begin([row("hers", "item", "message", 2, { by: "ann" })]);
  const second = await look(memory(), "ann");
  await pass(100);
  expect(ids(second.held.graph.get().knots)).toEqual(["hers"]);
  expect(["asked", "belief"].map((id) => second.held.graph.get().of(id))).toEqual([undefined, undefined]);
  expect([localStorage.length, sessionStorage.length]).toEqual([0, 0]);
});

test("what was let go of because less may be seen is gone at once and read from the start", async () => {
  nora.begin(matter());
  const { client, page, held } = await look();
  nora.rows = [];
  const reset = client.resetQueries({ queryKey: ["graph"] });
  expect(page.getCurrentResult().data).toBeUndefined();
  await pass(50);
  await reset;
  const now: Held = page.getCurrentResult().data!;
  expect(now).not.toBe(held);
  expect(now.graph.get().knots).toEqual([]);
  // Whoever says something first after that has a strip of their own.
  nora.rows = [said("hello", 0)];
  await now.renew();
  expect(now.graph.get().lanes.map((l) => l.by)).toEqual(["ben", "ann", null, "nora"]);
});
