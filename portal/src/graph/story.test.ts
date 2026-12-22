import { expect, test } from "vitest";
import type { GraphRow } from "../api/proposed";
import { clothOf } from "./cloth";
import { dueOf, graphOf } from "./model";
import { linesAmong, storyOf, tellable, wayTo } from "./story";
import { ann, ben, hours, matter, nora, NOW, row } from "./testing";

const drawn = (rows: GraphRow[]) => graphOf(rows, NOW, "ben");
const g = drawn(matter());
const ids = (knots: { row: GraphRow }[]) => knots.map((k) => k.row.id);
const told = (rows: GraphRow[], id: string) => storyOf(drawn(rows).of(id)!).map((b) => [b.knot.row.id, b.says.replace("graph.tells.", "")]);

test("every line runs from what came first to what came of it, and one to a row that is not there is not drawn", () => {
  const ended = drawn([...matter(), row("done", "intention", "achieve", 5, { state: "settled", ending: "achieved", ended_at: hours(-1), lines: [{ to: "thanks", as: "closed_by" }] }), row("thanks", "item", "message", 1, { by: ann })]);
  expect(ended.links).toHaveLength(7);
  for (const l of ended.links) expect(l.from.t!).toBeLessThan(l.to.t!);
  expect(ended.links.find((l) => l.as === "closed_by")).toMatchObject({ from: { row: { id: "done" } }, to: { row: { id: "thanks" } } });
});

test("whoever looks has the nearest strip and Nora the farthest, and what a row rests on stands lower than it", () => {
  const all = drawn([...matter(), row("rain", "item", "notice", 3), row("wrote", "item", "sent", 2, { by: nora })]);
  expect(all.lanes.map((l) => l.by?.id ?? null)).toEqual(["ben", "ann", null, "nora"]);
  const heights = ["asked", "talk", "belief", "aim"].map((id) => g.of(id)!.y);
  expect(heights).toEqual([...heights].sort((a, b) => a - b));
});

test("the open matters come soonest due first, and those with nothing due last", () => {
  const open = (id: string, due: string | null) => row(id, "intention", "achieve", 5, { state: "open", due_at: due, page: { kind: "thread", id } });
  const all = drawn([open("never", null), open("late", hours(40)), open("soon", hours(3)), ...matter()]);
  expect(ids(all.open)).toEqual(["aim", "soon", "late", "never"]);
  expect(all.open.map((k) => dueOf(k) === null)).toEqual([false, false, false, true]);
});

test("a time that is missing or cannot be read is none, never a number that is not one", () => {
  const odd = drawn([...matter(), row("ann", "entity", "person", null), row("when", "item", "message", 1, { at: "some day" }), row("endless", "intention", "achieve", 2, { state: "open", due_at: "soon" })]);
  expect(["ann", "when"].map((id) => odd.of(id)!.t)).toEqual([null, null]);
  expect(odd.of("endless")!.end).toBeNull();
  expect(ids(odd.knots)).not.toContain("when");
  const cloth = clothOf(odd);
  for (const numbers of [cloth.lines, cloth.marks, cloth.openLines, cloth.openMarks]) expect(numbers.every(Number.isFinite)).toBe(true);
});

test("a graph of any size is laid out", () => {
  const many = Array.from({ length: 150_000 }, (_, i) => row(`r${i}`, "item", "message", 1 + i / 40, { by: i % 2 ? ann : ben }));
  const large = drawn([...matter(), ...many]);
  expect(large.last).toBeCloseTo(2 / 24, 6);
  expect(clothOf(large).marks.length).toBeGreaterThan(many.length);
});

test("a row leads back to the first words and on to what is still to come", () => {
  expect(ids(wayTo(g.of("aim")!, "before", 90).knots)).toEqual(["belief", "talk", "asked", "agreed"]);
  expect(ids(wayTo(g.of("asked")!, "after", 90).knots)).toEqual(["talk", "belief", "aim", "step"]);
});

test("a story begins with what somebody said and ends with what comes next, whichever row it is asked of", () => {
  const story = [["asked", "said"], ["agreed", "said"], ["belief", "knew"], ["aim", "means"], ["step", "next"]];
  expect(told(matter(), "aim")).toEqual(story);
  expect(told(matter(), "asked")).toEqual(story);
  expect(ids(tellable(g))).toEqual(["aim"]);
});

test("what somebody has no time for did not come about, so it is not told", () => {
  expect(told([...matter(), row("ann", "entity", "person", null)], "ann")).toEqual([]);
});

test("a story keeps to three of many messages, the first, the last and the nearest, and leaves out what has no words", () => {
  const more = [7.9, 7.8, 7.7, 7.6].map((ago, i) => row(`more-${i}`, "item", "message", ago, { by: ann, text: i === 3 ? null : `more ${i}` }));
  const rows = matter().map((r) => (r.id === "talk" ? { ...r, lines: [...more.map((m) => ({ to: m.id, as: "cites" as const })), ...r.lines] } : r));
  const said = told([...rows, ...more], "aim").filter(([, says]) => says === "said").map(([id]) => id);
  expect(said).toEqual(["asked", "more-0", "more-2"]);
});

test("a settled matter can be told once a step of it was done, and its story ends with the words that ended it", () => {
  const settled = matter().map((r): GraphRow => (r.id === "aim" ? { ...r, state: "settled", ending: "achieved", ended_at: hours(-1), lines: [...r.lines, { to: "thanks", as: "closed_by" }] }
    : r.id === "step" ? { ...r, state: "settled", ending: "achieved", due_at: null, ended_at: hours(-3) } : r));
  const rows = [...settled, row("thanks", "item", "message", 1, { by: ann })];
  expect(told(rows, "aim").at(-1)).toEqual(["thanks", "ended"]);
  expect(ids(tellable(drawn(rows)))).toEqual(["aim"]);
  expect(ids(tellable(drawn(rows.filter((r) => r.id !== "step"))))).toEqual([]);
});

test("a belief somebody questions is not told as something she knew, nor a photo as something seen", () => {
  const rows = matter().map((r): GraphRow => (r.id === "belief" ? { ...r, state: "disputed" } : r));
  expect(told(rows, "aim")).toContainEqual(["belief", "questioned"]);
  expect(told([row("sky", "item", "photo", 1, { by: ann })], "sky")).toEqual([["sky", "graph.what.shared"]]);
});

test("between rows that are told, one that stands between two of them holds them together", () => {
  const { links, between } = linesAmong(new Set(["asked", "belief"].map((id) => g.of(id)!)));
  expect(ids(between)).toEqual(["talk"]);
  expect(links.map((l) => [l.from.row.id, l.to.row.id])).toEqual([["talk", "belief"], ["asked", "talk"]]);
});
