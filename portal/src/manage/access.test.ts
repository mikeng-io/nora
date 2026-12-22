import { expect, test } from "vitest";
import type { Action, Member, Place, Reason, Verdict } from "../api/proposed";
import { inTree, letBack, levelOf, toChoose, why } from "./access";

const BY = { id: "you", name: "Ines" };
const gave = (place: string, effect: Reason["effect"] = "allow", to: Reason["to"] = "person"): Reason => ({ effect, place, to, source: { kind: "given", by: BY, at: "2026-12-01T00:00:00Z" } });
const listed = (room: string): Reason => ({ effect: "allow", place: room, to: "person", source: { kind: "list", room } });
const on = (place: string, actions: Action[], allowed: boolean, ...because: Reason[]): Verdict[] => actions.map((action) => ({ place, action, allowed, because }));
const member = (...verdicts: Verdict[]): Member => ({ person: { id: "theo", name: "Theo" }, accounts: [], suspended: false, verdicts });
const BOTH: Action[] = ["view", "speak"];

test.each([
  ["talk", on("room", BOTH, true, gave("room"))],
  ["speak", on("room", ["speak"], true, gave("room", "allow", "anyone"))],
  ["look", on("room", ["view"], true, gave("room"))],
  ["shut", on("room", BOTH, false, gave("room", "deny"))],
  ["look", [...on("room", ["view"], true, gave("room")), ...on("room", ["speak"], false, gave("room", "deny"))]],
  ["none", on("elsewhere", BOTH, true, gave("elsewhere"))],
] as const)("what is allowed in a place is said as one thing: %s", (level, verdicts) => {
  expect(levelOf([...verdicts], "room")).toBe(level);
});

test("the reason is that of the most that is allowed", () => {
  expect(why([...on("room", ["view"], true, listed("room")), ...on("room", ["speak"], true, gave("unit"))], "room")).toEqual([gave("unit")]);
  expect(why(on("room", BOTH, false, gave("unit", "deny")), "room")).toEqual([gave("unit", "deny")]);
});

test("more is allowed by a statement in that very place, and only for what is missing", () => {
  expect(toChoose(member(...on("room", ["view"], true, gave("unit"))), "room", "talk")).toEqual({ ops: [{ kind: "allow", person: "theo", actions: ["speak"], place: "room" }], against: [] });
});

test("what was given in that place is taken back there", () => {
  const given = member(...on("room", BOTH, true, gave("room")));
  expect(toChoose(given, "room", "none")).toEqual({ ops: [{ kind: "retract_allow", person: "theo", actions: BOTH, place: "room" }], against: [] });
  expect(toChoose(given, "room", "look").ops).toEqual([{ kind: "retract_allow", person: "theo", actions: ["speak"], place: "room" }]);
});

test.each([["a room's list", listed("room")], ["a wider place", gave("unit")], ["anyone", gave("room", "allow", "anyone")]])("where %s still allows it, only a deny ends it, and that is said", (_, still) => {
  expect(toChoose(member(...on("room", ["speak"], true, still)), "room", "none")).toEqual({ ops: [{ kind: "deny", person: "theo", actions: ["speak"], place: "room" }], against: [still] });
  // Given there as well, its own statement goes too.
  expect(toChoose(member(...on("room", ["speak"], true, gave("room"), still)), "room", "none").ops.map((op) => op.kind)).toEqual(["retract_allow", "deny"]);
});

test("somebody is let back in only where they were shut out", () => {
  const out = member(...on("unit", BOTH, false, gave("unit", "deny")), ...on("unit", ["direct"], false, gave("unit", "deny")), ...on("room", BOTH, false, gave("unit", "deny")));
  expect(letBack(out, "unit")).toEqual([{ kind: "retract_deny", person: "theo", actions: ["view", "speak", "direct"], place: "unit" }]);
  expect(letBack(out, "room")).toEqual([]);
});

test("places come in the order of the tree", () => {
  const at = (id: string, parent: string | null): Place => ({ id, parent, kind: "room", name: id, platform: null, yours: [], primary: false, room: null });
  expect(inTree([at("unit", null), at("deep", "server"), at("server", "unit"), at("room", "unit")]).map(({ place, depth }) => [place.id, depth])).toEqual([["unit", 0], ["server", 1], ["deep", 2], ["room", 1]]);
});
