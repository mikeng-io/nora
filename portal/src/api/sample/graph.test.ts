import { beforeAll, expect, test } from "vitest";
import { LINES, type HoldingWhole } from "../holdings";
import { people, rooms, UNIT } from "./common";
import { holding, holdings, holdingWords } from "./graph";
import { claims } from "./merged";
import { announce, sampleState } from "./state";
import { sampleThreads } from "./threads";

const LONG_AGO = "2000-01-01T00:00:00Z";
let rows: HoldingWhole[], of: Map<string, HoldingWhole>;
function read(asked: { since: string; until?: string } | { open: true } = { since: LONG_AGO }): string[] {
  const all: string[] = [];
  for (let cursor: string | null = null; ;) {
    const page = holdings({ unit: UNIT, ...asked, cursor, limit: 5_000 });
    expect(page.items.length).toBeLessThanOrEqual(1_000);
    expect(page.items.every((r) => r.text === null && r.words === "not_sent")).toBe(true);
    all.push(...page.items.map((r) => r.id));
    if (!(cursor = page.next_cursor)) return all;
  }
}
beforeAll(() => {
  rows = read().map((id) => holding(id)!);
  of = new Map(rows.map((r) => [r.id, r]));
});

test("the sample is as large as a group's year, and no line leads to a row that is not in it", () => {
  expect(rows.length).toBeGreaterThan(6_000);
  expect(of.size).toBe(rows.length);
  expect(rows.flatMap((r) => r.lines.filter((l) => !of.has(l.to)))).toEqual([]);
  expect(Math.max(...rows.map((r) => r.lines.length))).toBeLessThanOrEqual(LINES);
});

test("two stretches side by side have what one over both has, and what is open comes however old it is", () => {
  const middle = rows[Math.floor(rows.length / 2)]!.at!;
  expect([...read({ since: middle }), ...read({ since: LONG_AGO, until: middle })]).toEqual(rows.map((r) => r.id));
  const open = rows.filter((r) => r.state === "open" || (r.form === "situation" && (r.state === "current" || r.state === "disputed")));
  expect(read({ open: true })).toEqual(open.map((r) => r.id).toSorted());
  expect(holdings({ unit: "another", since: LONG_AGO, cursor: null, limit: 10 }).items).toEqual([]);
});

test("words come for the rows that are asked for, and one that is not there is missing", () => {
  const some = rows.filter((r) => r.text).slice(0, 3);
  expect(holdingWords(UNIT, [...some.map((r) => r.id), "nobody"]).items.map((r) => r.text)).toEqual(some.map((r) => r.text));
  expect(holdingWords(UNIT, rows.slice(0, 80).map((r) => r.id)).items).toHaveLength(50);
  expect(holding("nobody")).toBeNull();
});

test("nothing rests on what came after it", () => {
  const late = rows.flatMap((r) => r.lines.filter((l) => (l.type === "closed_by" ? of.get(l.to)!.at! < r.at! : of.get(l.to)!.at! > r.at!)));
  expect(late).toEqual([]);
});

test("a belief the person it is about calls wrong is gone at once, and what they had said, and every other row, stays", () => {
  const cited = of.get("claim-bills")!.lines.map((l) => l.to);
  expect(cited.length).toBeGreaterThan(0);
  sampleState.hidden.add("claim-bills");
  announce("you");
  try {
    const left = read();
    expect(left).toEqual(rows.map((r) => r.id).filter((id) => id !== "claim-bills"));
    expect(cited.every((id) => left.includes(id))).toBe(true);
    expect(left.flatMap((id) => holding(id)!.lines).some((l) => l.to === "claim-bills")).toBe(false);
  } finally {
    sampleState.hidden.clear();
    announce("you");
  }
});

test("a belief about something that is over is settled, with when it ended where that is known, and one that somebody else questions says so", () => {
  const beliefs = rows.filter((r) => r.kind === "claim");
  expect(new Set(beliefs.map((r) => r.state))).toEqual(new Set(["current", "settled", "disputed"]));
  expect(beliefs.filter((r) => r.state !== "settled" && r.ended_at)).toEqual([]);
  expect(new Set(beliefs.filter((r) => r.state === "settled").map((r) => !!r.ended_at))).toEqual(new Set([true, false]));
});

test("what people said outside a room the viewer is in has no words, and what she believes about a person is only about the viewer", () => {
  const known = Object.values(rooms).map((r) => r.id), said = rows.filter((r) => r.form === "message");
  expect(said.filter((r) => r.text !== null && r.by !== "nora" && !known.includes(r.room?.id ?? ""))).toEqual([]);
  const kept = claims().payload!.items.filter((c) => c.from_direct_room);
  expect(kept.length).toBeGreaterThan(0);
  for (const c of kept) for (const l of of.get(c.id)!.lines) expect(of.get(l.to)).toMatchObject({ text: null, room: null });
  expect(said.filter((r) => r.by && r.by !== "nora" && !r.people.some((p) => p.id === r.by))).toEqual([]);
  const about = rows.filter((r) => ["trait", "fact", "guess"].includes(r.form!) && r.room === null).flatMap((r) => r.people.map((p) => p.id));
  expect(about.filter((id) => id !== people.you.id)).toEqual([]);
});

test("every matter Threads lists is there and open, and leads to its thread by the same name", () => {
  const open = read({ open: true });
  for (const th of sampleThreads(new Date())) {
    expect(open).toContain(th.anchor);
    expect(of.get(th.anchor)).toMatchObject({ thread: th.id, text: th.text });
  }
});

test("every row says something, as Nora serves them, and no conversation is of one message", () => {
  expect(rows.every((r) => (r.text === null) === (r.words !== "sent"))).toBe(true);
  // A voice message says what it is, and what was counted has its numbers.
  expect(new Set(rows.filter((r) => r.words === "none" && !r.attached.length).map((r) => r.form))).toEqual(new Set(["count"]));
  expect(rows.filter((r) => r.form === "count" && !r.replies && !r.reactions)).toEqual([]);
  expect(rows.filter((r) => r.form === "exchange" && r.lines.length < 2)).toEqual([]);
  expect(rows.filter((r) => r.of && of.get(r.of)?.text !== r.text)).toEqual([]);
  const known = { item: ["message", "media", "reaction", "edit", "removal", "page", "post", "change"], aggregate: ["exchange", "count", "object"], claim: ["fact", "trait", "guess", "situation"], intention: ["achieve", "maintain"] };
  expect(rows.filter((r) => !known[r.kind].includes(r.form!))).toEqual([]);
});
test("a matter she knew less of before says what she held of it then, and only with its words", () => {
  const open = holdings({ unit: UNIT, open: true, cursor: null, limit: 1_000 }).items, words = open.flatMap((r) => holdingWords(UNIT, [r.id]).items).filter((r) => r.before);
  expect(open.every((r) => r.before === null)).toBe(true);
  expect(words.map((r) => [r.kind, r.before!.written_at! < r.written_at!])).toEqual(expect.arrayContaining([["claim", true], ["intention", true]]));
  expect(words.every((r) => r.kind === "intention" || r.form === "situation")).toBe(true);
});
