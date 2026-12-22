import { beforeAll, expect, test } from "vitest";
import type { GraphRow } from "../proposed";
import { people, rooms } from "./common";
import { graphRows } from "./graph";
import { claims } from "./merged";
import { sampleState } from "./state";
import { sampleThreads } from "./threads";

let rows: GraphRow[], of: Map<string, GraphRow>;
function read(): GraphRow[] {
  const all: GraphRow[] = [];
  for (let cursor: string | null = null, page; ; cursor = page.next_cursor) {
    page = graphRows(cursor);
    expect(page.items.length).toBeLessThanOrEqual(500);
    all.push(...page.items);
    if (!page.next_cursor) return all;
  }
}
beforeAll(() => {
  rows = read();
  of = new Map(rows.map((r) => [r.id, r]));
});

test("the sample is as large as a group's half year, and no line leads to a row that is not in it", () => {
  expect(rows.length).toBeGreaterThan(3_000);
  expect(of.size).toBe(rows.length);
  expect(rows.flatMap((r) => r.lines.filter((l) => !of.has(l.to)))).toEqual([]);
  expect(Math.max(...rows.map((r) => r.lines.length))).toBeLessThanOrEqual(32);
});

test("nothing rests on what came after it", () => {
  const late = rows.flatMap((r) => r.lines.filter((l) => {
    const to = of.get(l.to)!;
    if (l.as === "about" || !r.at || !to.at) return false;
    return l.as === "closed_by" ? to.at < r.at : to.at > r.at;
  }));
  expect(late).toEqual([]);
});

test("a belief the person it is about calls wrong is gone at once, and what they had said, and every other row, stays", () => {
  const cited = of.get("claim-bills")!.lines.filter((l) => l.as === "cites").map((l) => l.to);
  expect(cited.length).toBeGreaterThan(0);
  sampleState.disputed.add("claim-bills");
  try {
    const left = read();
    expect(left.map((r) => r.id)).toEqual(rows.map((r) => r.id).filter((id) => id !== "claim-bills"));
    expect(cited.every((id) => left.some((r) => r.id === id))).toBe(true);
    expect(left.flatMap((r) => r.lines).some((l) => l.to === "claim-bills")).toBe(false);
  } finally {
    sampleState.disputed.clear();
  }
});

test("a belief about something that is over says when it ended, and one that somebody else questions says so", () => {
  const beliefs = rows.filter((r) => r.kind === "claim");
  expect(new Set(beliefs.map((r) => r.state))).toEqual(new Set(["current", "settled", "disputed"]));
  expect(beliefs.filter((r) => (r.state === "settled") !== !!r.ended_at)).toEqual([]);
});

test("words said outside a room the viewer is in never show, and what she believes about a person is only about the viewer", () => {
  const known = Object.values(rooms).map((r) => r.id);
  const said = rows.filter((r) => r.kind === "item" && (r.form === "message" || r.form === "sent"));
  expect(said.filter((r) => r.text && !known.includes(r.room?.id ?? ""))).toEqual([]);
  const kept = Object.values(claims().payload!.items).filter((c) => c.from_direct_room);
  expect(kept.length).toBeGreaterThan(0);
  for (const c of kept) for (const l of of.get(c.id)!.lines.filter((l) => l.as === "cites")) expect(of.get(l.to)).toMatchObject({ text: null, room: null });
  expect(said.some((r) => r.text)).toBe(true);
  expect(said.some((r) => r.text === null)).toBe(true);
  const traits = rows.filter((r) => ["trait", "fact", "guess"].includes(r.form));
  const others = traits.filter((r) => r.lines.some((l) => l.as === "about" && of.get(l.to)?.form === "person" && l.to !== people.you.id));
  expect(traits.length).toBeGreaterThan(0);
  expect(others).toEqual([]);
});

test("the matters that are open are the ones Threads lists, by the same names", () => {
  for (const th of sampleThreads(new Date())) expect(of.get(th.id)?.page).toEqual({ kind: "thread", id: th.id });
});
