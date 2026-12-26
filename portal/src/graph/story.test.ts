import { expect, test, vi } from "vitest";
import type { ThreadItem } from "../api/client";
import type { Holding } from "../api/holdings";
import { tiesOf } from "./Card";
import { dueOf, mattersOf } from "./model";
import { linesAmong, storyOf, tellable, wayTo } from "./story";
import { graphOf, hours, line, matter, row } from "./testing";

vi.mock("../now", () => { const at = Date.parse("2026-05-10T12:00:00Z"); return { nowMs: () => at, now: () => new Date(at), pace: () => 1 }; });

const g = await graphOf(matter());
const ids = (knots: { row: Holding }[]) => knots.map((k) => k.row.id);
const told = async (rows: Holding[], id: string) => storyOf((await graphOf(rows)).of(id)!).map((b) => [b.knot.row.id, b.says.replace("graph.tells.", "")]);
const change = (id: string, more: Partial<Holding>) => matter().map((r) => (r.id === id ? { ...r, ...more } : r));

test("every line runs from what came first to what came of it, and one to a row that is not there is not drawn", async () => {
  const ended = await graphOf([...matter(), row("done", "intention", "achieve", 5, { state: "ended", ending: "achieved", ended_at: hours(-1), lines: line("closed_by", "thanks", "unseen") }), row("thanks", "item", "message", 1, { by: "ann" })]);
  const links = ended.knots.flatMap((k) => k.before);
  expect(links).toHaveLength(6);
  for (const l of links) expect(l.from.t).toBeLessThan(l.to.t);
  expect(links.find((l) => l.as === "closed_by")).toMatchObject({ from: { row: { id: "done" } }, to: { row: { id: "thanks" } } });
});

test("whoever looks has the nearest strip and Nora the farthest, and what a row rests on stands lower than it", async () => {
  const all = await graphOf([...matter(), row("rain", "item", "change", 3), row("gone", "item", "message", 3, { by: "unnamed" }), row("wrote", "item", "message", 2, { by: "nora" })]);
  expect(all.lanes.map((l) => l.by)).toEqual(["ben", "ann", null, "nora"]);
  expect(["agreed", "asked", "rain", "gone", "wrote"].map((id) => Math.floor(all.of(id)!.z))).toEqual([0, 1, 2, 2, 3]);
  const heights = ["asked", "talk", "belief", "aim"].map((id) => g.of(id)!.y);
  expect(heights).toEqual(heights.toSorted((a, b) => a - b));
});

test("the matters that go on are what is no step of another, soonest due first, and those with nothing due last", async () => {
  const open = (id: string, due: string | null, more: Partial<Holding> = {}) => row(id, "intention", "achieve", 5, { state: "open", due_at: due, ...more });
  const goes = (id: string) => row(id, "claim", "situation", 5, { state: "current" });
  const all = await graphOf([open("never", null), open("late", hours(40)), open("soon", hours(3)), goes("alone"), goes("acted on"), open("acts", hours(50), { lines: line("rests_on", "acted on") }), row("over", "claim", "situation", 5, { state: "settled" }), ...matter()]);
  const matters = mattersOf(all);
  expect(ids(matters)).toEqual(["aim", "soon", "late", "acts", "never", "alone"]);
  expect(matters.map((k) => dueOf(k, 0) === null)).toEqual([false, false, false, false, true, true]);
});

test("a time that cannot be read is none, never a number that is not one", async () => {
  const odd = await graphOf([...matter(), row("when", "item", "message", 1, { at: "some day" }), row("endless", "intention", "achieve", 2, { state: "open", due_at: "soon" })]);
  expect(odd.of("when")).toBeUndefined();
  expect(odd.of("endless")!.end).toBeNull();
  for (const { lines, marks } of [...odd.layers, odd.air]) expect([...lines, ...marks].every(Number.isFinite)).toBe(true);
});

test("a graph of any size is laid out", async () => {
  const many = Array.from({ length: 150_000 }, (_, i) => row(`r${i}`, "item", "message", 1 + i / 40, { by: i % 2 ? "ann" : "ben" }));
  const large = await graphOf([...matter(), ...many]);
  expect(large.last).toBeCloseTo(2 / 24, 6);
  expect(large.layers[1]!.marks.length).toBeGreaterThan(many.length);
});

test("a row leads back to the first words and on to what is still to come", () => {
  expect(ids(wayTo(g.of("aim")!, "before", 90).knots)).toEqual(["belief", "talk", "asked", "agreed"]);
  expect(ids(wayTo(g.of("asked")!, "after", 90).knots)).toEqual(["talk", "belief", "aim", "step"]);
});

test("a story begins with what somebody said and ends with what comes next, whichever row it is asked of", async () => {
  const story = [["asked", "said"], ["agreed", "said"], ["belief", "knew"], ["aim", "means"], ["step", "next"]];
  expect(await told(matter(), "aim")).toEqual(story);
  expect(await told(matter(), "asked")).toEqual(story);
  expect(ids(tellable(g))).toEqual(["aim"]);
});

test("a story keeps to three of many messages, the first, the last and the nearest, and leaves out what was said in private", async () => {
  const more = [7.9, 7.8, 7.7, 7.6].map((ago, i) => row(`more-${i}`, "item", "message", ago, { by: "ann", ...(i === 3 && { room: null, text: null, words: "direct_room" as const }) }));
  const rows = change("talk", { lines: line("cites", ...more.map((m) => m.id), "asked", "agreed") });
  const said = (await told([...rows, ...more], "aim")).filter(([, says]) => says === "said").map(([id]) => id);
  expect(said).toEqual(["asked", "more-0", "more-2"]);
});

test("a matter that ended can be told once a step of it was done, and its story ends with the words that ended it", async () => {
  const ended = change("aim", { state: "ended", ending: "achieved", ended_at: hours(-1), lines: [...line("rests_on", "belief"), ...line("closed_by", "thanks")] })
    .map((r): Holding => (r.id === "step" ? { ...r, state: "ended", ending: "achieved", due_at: null, ended_at: hours(-3) } : r));
  const rows = [...ended, row("thanks", "item", "message", 1, { by: "ann" })];
  expect((await told(rows, "aim")).at(-1)).toEqual(["thanks", "ended"]);
  expect(ids(tellable(await graphOf(rows)))).toEqual(["aim"]);
  expect(ids(tellable(await graphOf(rows.filter((r) => r.id !== "step"))))).toEqual([]);
});

test("a belief somebody questions is not told as something she knew, nor a photo as something seen", async () => {
  expect(await told(change("belief", { state: "disputed" }), "aim")).toContainEqual(["belief", "questioned"]);
  expect(await told([row("sky", "item", "media", 1, { by: "ann" })], "sky")).toEqual([["sky", "graph.what.shared"]]);
});

test("between rows that are told, one that stands between two of them holds them together", () => {
  const { links, between } = linesAmong(new Set(["asked", "belief"].map((id) => g.of(id)!)));
  expect(ids(between)).toEqual(["talk"]);
  expect(links.map((l) => [l.from.row.id, l.to.row.id])).toEqual([["talk", "belief"], ["asked", "talk"]]);
});

test("what has no words is not told, whether or not that was read yet", async () => {
  const more = [row("counted", "aggregate", "count", 6.5, { lines: line("cites", "talk") }), row("looked", "item", "page", 6.4, { by: "nora" }), row("sticker", "item", "message", 6.3, { by: "ann", text: null, words: "none" })];
  const rows = [...change("belief", { lines: line("cites", "talk", ...more.map((r) => r.id)) }), ...more];
  expect((await told(rows, "aim")).map(([id]) => id)).toEqual(["asked", "agreed", "belief", "aim", "step"]);
});

test("what a row hangs together with is counted from what can be seen: messages under it, notes over it and the matter it is part of", async () => {
  const tied = async (rows: Holding[], id: string) => { const all = await graphOf(rows); all.of("aim")!.matter = {} as ThreadItem; const { said, notes, matters } = tiesOf(all.of(id)!); return [said, notes, ids(matters)]; };
  expect(await tied(matter(), "belief")).toEqual([2, 2, ["aim"]]);
  // A message that nobody may see is not named either, and nothing says that there was another. One that is named and not there yet leaves the number out.
  const talk = change("talk", { lines: line("cites", "agreed") });
  expect(await tied(talk.filter((r) => r.id !== "asked"), "belief")).toEqual([1, 2, ["aim"]]);
  expect(await tied(matter().filter((r) => r.id !== "asked"), "belief")).toEqual([0, 2, ["aim"]]);
  // What she looked up, and what somebody pinned, are no messages.
  const more = change("belief", { lines: line("cites", "talk", "looked", "pin") });
  expect(await tied([...more, row("looked", "item", "page", 7), row("pin", "item", "change", 7, { what: "pinned" })], "belief")).toEqual([2, 2, ["aim"]]);
});
