import { beforeAll, expect, test } from "vitest";
import type { GraphRow } from "../api/proposed";
import { graphOf, type Graph } from "./model";
import { storyOf, tellable, wayTo } from "./story";

const NOW = Date.parse("2026-05-10T12:00:00Z");
const ann = { id: "ann", name: "Ann" }, ben = { id: "ben", name: "Ben" };
const row = (id: string, kind: GraphRow["kind"], form: GraphRow["form"], hoursAgo: number, more: Partial<GraphRow> = {}): GraphRow => ({
  id, kind, form, text: `words of ${id}`, by: null, room: null, at: new Date(NOW - hoursAgo * 3_600_000).toISOString(), ended_at: null, due_at: null,
  reasoning: null, confidence: null, state: null, ending: null, page: null, lines: [], ...more,
});
const rows = [
  row("asked", "item", "message", 9, { by: ann }), row("agreed", "item", "message", 8, { by: ben, lines: [{ to: "asked", as: "answers" }] }),
  row("talk", "aggregate", "exchange", 7, { lines: [{ to: "asked", as: "cites" }, { to: "agreed", as: "cites" }, { to: "unseen", as: "cites" }] }),
  row("belief", "claim", "situation", 6, { confidence: "high", state: "current", lines: [{ to: "talk", as: "cites" }] }),
  row("aim", "intention", "achieve", 5, { state: "open", page: { kind: "thread", id: "aim" }, lines: [{ to: "belief", as: "rests_on" }] }),
  row("step", "intention", "achieve", 4, { state: "open", due_at: new Date(NOW + 7_200_000).toISOString(), lines: [{ to: "aim", as: "serves" }] }),
];
let g: Graph;
beforeAll(() => { g = graphOf(rows, NOW, "ben"); });
const ids = (knots: { row: GraphRow }[]) => knots.map((k) => k.row.id);

test("every line runs from what came first to what came of it, and one to a row that is not there is not drawn", () => {
  expect(g.links).toHaveLength(6);
  for (const l of g.links) expect(l.from.t).toBeLessThan(l.to.t);
});

test("whoever looks has the nearest strip, and what a row rests on stands lower than it", () => {
  expect(g.lanes.map((l) => l.by?.id)).toEqual(["ben", "ann"]);
  const heights = ["asked", "talk", "belief", "aim"].map((id) => g.of(id)!.y);
  expect(heights).toEqual([...heights].sort((a, b) => a - b));
});

test("a row leads back to the first words and on to what is still to come", () => {
  expect(ids(wayTo(g.of("aim")!, "before", 90).knots)).toEqual(["belief", "talk", "asked", "agreed"]);
  expect(ids(wayTo(g.of("asked")!, "after", 90).knots)).toEqual(["talk", "belief", "aim", "step"]);
});

test("a story begins with what somebody said and ends with what comes next, whichever row it is asked of", () => {
  const story = ids(storyOf(g.of("aim")!).map((b) => b.knot));
  expect(story).toEqual(["asked", "agreed", "belief", "aim", "step"]);
  expect(ids(storyOf(g.of("asked")!).map((b) => b.knot))).toEqual(story);
  expect(ids(tellable(g))).toEqual(["aim"]);
});
