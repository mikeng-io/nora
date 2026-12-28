import { expect, test } from "vitest";
import type { Action, Place, Statement } from "../api/managed";
import { above, ALLOWS, effective, given, inTree, keepsOn, looksAfter, pending, reader, seen, states, toChoose, toMake, type Choice } from "./access";

type Source = Statement["sources"][number];
const AUTHORED: Source = { kind: "authored", resource: null }, LIST: Source = { kind: "member_list", resource: "room" };
const THEO = { id: "theo", name: "Theo" }, BOTH: Action[] = ["view", "speak"];
const stands = (actions: Action[], more: Partial<Statement> = {}): Statement[] =>
  actions.map((action) => ({ subject: THEO, resource: "room", action, effect: "allow", sources: [AUTHORED], since: "2026-12-01T00:00:00Z", in_force: true, revision: "one", ...more }));
const deny: Partial<Statement> = { effect: "deny" }, list: Partial<Statement> = { sources: [LIST] };
const room = { id: "room", primary: false }, unit = { id: "room", primary: true };
const op = (kind: string, ...actions: Action[]) => ({ kind, subject: "theo", actions, place: "room" });

test("what stands on a place is read as one thing, a deny wins, and a deny of one of the two is no shut-out", () => {
  expect([[], stands(BOTH), stands(["speak"]), stands(["view"])].map(given)).toEqual(["none", "talk", "speak", "look"]);
  expect(given([...stands(BOTH), ...stands(BOTH, deny)])).toBe("shut");
  expect(given([...stands(BOTH), ...stands(["speak"], deny)])).toBe("look");
  expect([stands(["speak"], deny), stands(["view"], deny)].map(given)).toEqual(["mute", "blind"]);
});

test("of talking and looking, the one that is not in force yet is named where the other is", () => {
  const wait = { in_force: false };
  expect([
    stands(BOTH), stands(BOTH, wait), stands(["speak"], wait),
    [...stands(["view"]), ...stands(["speak"], wait)], [...stands(["speak"]), ...stands(["view"], wait)],
    [...stands(["view"]), ...stands(["direct"], wait)],
  ].map(pending)).toEqual([null, "all", "all", "speak", "view", "all"]);
});

/** What may stand for one action: allowed by nobody, somebody, a list or both, and denied or not. */
const starts = (action: Action) => [[], [AUTHORED], [LIST], [LIST, AUTHORED]].flatMap((sources) => [false, true].map((no) => [...(sources.length ? stands([action], { sources }) : []), ...(no ? stands([action], deny) : [])]));
/** What stands after one operation, by the rules of docs/design/identity/access.md. */
function after(own: Statement[], { kind, actions }: ReturnType<typeof toChoose>["ops"][number]): Statement[] {
  const effect = kind.endsWith("allow") ? "allow" : "deny", is = (s: Statement) => s.effect === effect && actions.includes(s.action);
  if (kind.startsWith("retract")) return own.map((s) => (is(s) ? { ...s, sources: s.sources.filter((f) => f.kind !== "authored") } : s)).filter((s) => s.sources.length);
  return [...own, ...stands(actions.filter((a) => !own.some((s) => s.effect === effect && s.action === a)), { effect })];
}
const allowed = (own: Statement[]) => (["view", "speak", "direct"] as Action[]).filter((a) => states(own, a) && !states(own, a, "deny"));

test("from anything that may stand, every choice ends as chosen or says what a list keeps, and allows nothing on the way", () => {
  for (const place of [room, unit]) for (const see of starts("view")) for (const talk of starts("speak")) for (const direct of place.primary ? starts("direct") : [[]]) for (const choice of ["none", "look", "talk", "shut"] as Choice[]) {
    const start = [...see, ...talk, ...direct], { ops, blocks } = toChoose(start, "theo", place, choice), steps = ops.reduce((all, o) => [...all, after(all.at(-1)!, o)], [start]), end = steps.at(-1)!;
    const listed = (a: Action) => !!states(start, a)?.sources.some((f) => f.kind === "member_list"), was = allowed(start), is = allowed(end), of = JSON.stringify({ start, choice });
    expect(is.filter((a) => a !== "direct"), of).toEqual(BOTH.filter((a) => ALLOWS[choice].includes(a)));
    for (const a of BOTH) {
      // Denied is what was chosen to be, what a list holds and was to end, and talking that was denied to somebody who is to look and no more.
      expect(!!states(end, a, "deny"), of).toBe(choice === "shut" || (!ALLOWS[choice].includes(a) && (listed(a) || (choice === "look" && !!states(start, a, "deny")))));
      expect(blocks.includes(a), of).toBe(choice !== "shut" && !ALLOWS[choice].includes(a) && listed(a) && !states(start, a, "deny"));
    }
    // What was given stays beneath a shut-out, and a list's hold stays whatever is chosen.
    if (choice === "shut") expect(end.filter((s) => s.effect === "allow"), of).toEqual(start.filter((s) => s.effect === "allow"));
    expect(end.filter((s) => s.effect === "allow" && s.sources.some((f) => f.kind === "member_list")).length, of).toBe(start.filter((s) => s.effect === "allow" && s.sources.some((f) => f.kind === "member_list")).length);
    // Private messages go with a shut-out and come back when it is ended with Talk or Not set, and not with Look.
    const noDirect = !!states(start, "direct", "deny"), ends = given(start) === "shut" && given(end) !== "shut" && choice !== "look";
    expect(!!states(end, "direct", "deny"), of).toBe(place.primary && choice === "shut" ? true : noDirect && !ends);
    for (const step of steps) expect(allowed(step).filter((a) => !was.includes(a) && !is.includes(a)), of).toEqual([]);
  }
});

test("to let somebody look and no more never lets them talk where something around the place allows it", () => {
  const around = stands([...BOTH, "direct"], { resource: "server" }), may = (own: Statement[]) => allowed([...own, ...around]);
  for (const see of starts("view")) for (const talk of starts("speak")) for (const direct of starts("direct")) {
    const start = [...see, ...talk, ...direct], end = toChoose(start, "theo", unit, "look").ops.reduce(after, start);
    expect(may(end).filter((a) => a !== "view" && !may(start).includes(a)), JSON.stringify(start)).toEqual([]);
  }
});

test("each statement is one operation, and a list held by somebody as well loses what they gave", () => {
  expect(toChoose([], "theo", room, "talk").ops).toEqual([op("allow", ...BOTH)]);
  expect(toChoose(stands(BOTH), "theo", room, "look").ops).toEqual([op("retract_allow", "speak")]);
  expect(toChoose(stands(BOTH), "theo", unit, "shut").ops).toEqual([op("deny", ...BOTH, "direct")]);
  expect(toChoose(stands(["speak"], { sources: [LIST, AUTHORED] }), "theo", room, "none")).toEqual({ ops: [op("deny", "speak"), op("retract_allow", "speak")], blocks: ["speak"] });
});

test("one action alone is given by lifting its deny as well, and what stands beneath that is not given twice", () => {
  expect(toMake(stands(["delegate"], deny), "theo", "room", [["delegate", "allow"]]).ops).toEqual([op("allow", "delegate"), op("retract_deny", "delegate")]);
  expect(toMake([...stands(["direct"]), ...stands(["direct"], deny)], "theo", "room", [["direct", "allow"]]).ops).toEqual([op("retract_deny", "direct")]);
  expect(toMake(stands(["direct"], list), "theo", "room", [["direct", "unset"]])).toEqual({ ops: [op("deny", "direct")], blocks: ["direct"] });
});

const at = (id: string, parent: string | null): Place => ({ id, parent, kind: "room", name: id, actions: [], origin: "declared", retired: false, platform: null, primary: null, listing: null, settings: null, revision: null, label: null, server: null, own: null, waiting: null, removed: null, tool_servers: null });
const places = [at("deep", "server"), at("unit", null), at("server", "unit"), at("room", "unit")];

test("the tree is read from the top down, and from a place up as far as it goes", () => {
  expect(inTree(places).map(({ place, depth }) => [place.id, depth])).toEqual([["unit", 0], ["server", 1], ["deep", 2], ["room", 1]]);
  expect(above(places, places[0]!).map((p) => p.id)).toEqual(["server", "unit"]);
});

test("whoever was given a management action looks after a place, there or around it, and one it was denied does not", () => {
  const does = (...own: Statement[]) => looksAfter(reader(own), "theo", places, at("room", "unit"));
  expect(does(...stands(["manage_members"]))).toBe(true);
  expect(does(...stands(["manage_members"], { resource: "unit" }))).toBe(true);
  expect(does(...stands(["manage_members"], { resource: "server" }))).toBe(false);
  expect(does(...stands(["manage_members"]), ...stands(["manage_members"], { ...deny, resource: "unit" }))).toBe(false);
  expect(does(...stands(BOTH))).toBe(false);
});

test("the settings and the accounts are given on the instance alone, and count there alone", () => {
  expect((["instance", "unit", "space", "room"] as const).map((kind) => keepsOn({ kind }, false).join(" "))).toEqual(["manage_members manage_grants manage_settings manage_credentials delegate", ...Array(3).fill("manage_members manage_grants delegate")]);
  // The one over rooms stands wherever Nora knows it.
  expect((["instance", "unit"] as const).map((kind) => keepsOn({ kind }, true).includes("manage_rooms" as never))).toEqual([true, true]);
  const top = { ...at("top", null), kind: "instance" as const }, all = [top, at("unit", "top"), at("room", "unit")];
  const does = (place: Place, ...own: Statement[]) => looksAfter(reader(own), "theo", all, place);
  const has = stands(["manage_settings"], { resource: "top" });
  expect([does(top, ...has), does(all[1]!, ...has), does(all[2]!, ...has)]).toEqual([true, false, false]);
  expect(does(all[2]!, ...stands(["manage_grants"], { resource: "top" }))).toBe(true);
});

test("what was given counts only where nothing around denies it in force, and what stood has a name also where it is nothing", () => {
  const room = at("room", "unit"), own = (...all: Statement[]) => effective(reader(all), "theo", places, room).own.map((s) => `${s.action} ${s.effect}`), around = { ...deny, resource: "unit" };
  expect(own(...stands(BOTH), ...stands(["speak"], around))).toEqual(["view allow"]);
  expect(own(...stands(BOTH), ...stands(["speak"], { ...around, in_force: false }))).toEqual(["view allow", "speak allow"]);
  expect(own(...stands(["view"], deny), ...stands(BOTH, around))).toEqual(["view deny"]);
  expect([seen(stands(BOTH)), seen([])]).toEqual(["one", "nothing"]);
});
