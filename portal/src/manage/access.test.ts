import { expect, test } from "vitest";
import type { Action, Place, Source, Statement } from "../api/proposed";
import { above, given, inTree, looksAfter, on, toChoose } from "./access";

const AUTHORED: Source = { kind: "authored" }, LIST: Source = { kind: "member_list", resource: "room" };
const THEO = { id: "theo", name: "Theo" }, BOTH: Action[] = ["view", "speak"];
const stands = (actions: Action[], more: Partial<Statement> = {}): Statement[] =>
  actions.map((action) => ({ subject: THEO, place: "room", action, effect: "allow", sources: [AUTHORED], since: "2026-12-01T00:00:00Z", in_force: true, ...more }));
const deny: Partial<Statement> = { effect: "deny" }, list: Partial<Statement> = { sources: [LIST] };
const room = { id: "room", primary: false }, unit = { id: "room", primary: true };
const op = (kind: string, ...actions: Action[]) => ({ kind, subject: "theo", actions, place: "room" });

test.each<[string, Statement[]]>([
  ["talk", stands(BOTH)],
  ["speak", stands(["speak"])],
  ["look", stands(["view"])],
  ["look", [...stands(BOTH), ...stands(["speak"], deny)]],
  ["shut", [...stands(BOTH), ...stands(BOTH, deny)]],
  ["none", stands(["direct", "manage_members"])],
])("what was given on a place is said as one thing: %s", (is, own) => {
  expect(given(own)).toBe(is);
});

test("a place says only what stands on it, for the one it is asked about", () => {
  const all = [...stands(BOTH, { place: "unit" }), ...stands(["view"]), ...stands(["speak"], { subject: "anyone" })];
  expect(given(on(all, "theo", "room"))).toBe("look");
  expect(given(on(all, "anyone", "room"))).toBe("speak");
  expect(given(on(all, "mei", "room"))).toBe("none");
});

test("only what is missing is given, and only what somebody gave is taken back", () => {
  expect(toChoose(stands(["view"]), "theo", room, "talk")).toEqual({ ops: [op("allow", "speak")], listed: false });
  expect(toChoose(stands(BOTH), "theo", room, "look")).toEqual({ ops: [op("retract_allow", "speak")], listed: false });
  expect(toChoose(stands(BOTH), "theo", room, "none")).toEqual({ ops: [op("retract_allow", ...BOTH)], listed: false });
});

test("what a member list holds is ended by a deny alone, and that is said", () => {
  expect(toChoose(stands(BOTH, list), "theo", room, "none")).toEqual({ ops: [op("deny", ...BOTH)], listed: true });
  expect(toChoose(stands(BOTH, list), "theo", room, "look")).toEqual({ ops: [op("deny", "speak")], listed: true });
  // Given by somebody as well, that goes too.
  expect(toChoose(stands(["speak"], { sources: [LIST, AUTHORED] }), "theo", room, "none").ops).toEqual([op("retract_allow", "speak"), op("deny", "speak")]);
});

test("shut out, what was given stays beneath and is there again afterwards", () => {
  expect(toChoose(stands(BOTH), "theo", room, "shut")).toEqual({ ops: [op("deny", ...BOTH)], listed: false });
  expect(toChoose([...stands(BOTH), ...stands(BOTH, deny)], "theo", room, "talk")).toEqual({ ops: [op("retract_deny", ...BOTH)], listed: false });
});

test("shut out of the unit where private messages are allowed, somebody has none of those either", () => {
  expect(toChoose([], "theo", unit, "shut").ops).toEqual([op("deny", "view", "speak", "direct")]);
  expect(toChoose(stands([...BOTH, "direct"], deny), "theo", unit, "none").ops).toEqual([op("retract_deny", "view", "speak", "direct")]);
});

test("the tree is read from the top down, and from a place up as far as it goes", () => {
  const at = (id: string, parent: string | null): Place => ({ id, parent, kind: "room", name: id, actions: [], origin: "declared", retired: false });
  const places = [at("deep", "server"), at("unit", null), at("server", "unit"), at("room", "unit")];
  expect(inTree(places).map(({ place, depth }) => [place.id, depth])).toEqual([["unit", 0], ["server", 1], ["deep", 2], ["room", 1]]);
  expect(above(places, places[0]!).map((p) => p.id)).toEqual(["server", "unit"]);
});

test("whoever was shut out of an action does not look after a place by it", () => {
  expect(looksAfter(stands(["delegate"]), "theo", "room")).toBe(true);
  expect(looksAfter([...stands(["delegate"]), ...stands(["delegate"], deny)], "theo", "room")).toBe(false);
  expect(looksAfter(stands(BOTH), "theo", "room")).toBe(false);
});
