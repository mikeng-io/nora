import { beforeEach, expect, test, vi } from "vitest";
import type { LngLat, MapEvent, MapPlace, Person, Stay, Together } from "../api/proposed";
import { known, knownTogether, weekOf, type Part } from "./data";
import { placeAt, tracksOf, type Heard, type Track } from "./movement";
import { allPlaced, goesOn, lived, lostSince, placed, signal, whereAt, whereNow } from "./signal";
import { legName, spanOf, told, whereabouts } from "./words";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const at = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(at(s)).toISOString();
const clock = vi.hoisted(() => ({ ms: Date.parse("2026-12-20T14:50:00Z") }));
vi.mock("../now", () => ({ nowMs: () => clock.ms, now: () => new Date(clock.ms), pace: () => 1 }));
const NOW = at(3000);

const person = (id: string): Person => ({ id, name: id });
const stay = (who: string, place: string, from: number, to: number, point: LngLat | null = null): Stay =>
  ({ id: `${who}${from}`, person: person(who), place: { id: place, name: place }, since: iso(from), until: iso(to), coordinate: point && { latitude: point[1], longitude: point[0] } });
const line: LngLat[] = [[0, 0], [0.01, 0]];
/** Home until ten past, on the road until half past, then away until `end`. */
const dayOf = (end = 3600) => tracksOf([stay("p", "home", 0, 600, line[0]), stay("p", "away", 1800, end, line[1])], [{
  id: "t", person: person("p"), from_place: { id: "home", name: "home" }, to_place: { id: "away", name: "away" }, since: iso(600), until: iso(1800), kind: "driving", line: line.map(([longitude, latitude]) => ({ latitude, longitude })), stations: [],
}], () => undefined)[0]!;
const track = dayOf();
const kept = (id: string, point: LngLat): MapPlace => ({ id, name: `The ${id}`, kind: "saved", use: null, by: [], note: null, circle: "Room", at: point, radius_m: 60, revision: null });
const NONE = { places: [] as MapPlace[], events: [] as MapEvent[], rail: null, guess: null, days: [] };
const local = (s: number) => { const d = new Date(at(s)); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-"); };
const today = (part: Part) => weekOf({ ...NONE, days: [{ date: local(0), part, stays: [], trips: [], together: [] }] }, null);
const week = today("whole");
const fix = (s: number) => ({ at: at(s), place: placeAt(track, at(s))! });
const one = (s: number, more: Partial<Heard> = {}): Heard => ({ ...fix(s), from: fix(s), since: at(s), stale: false, driving: false, ...more });
const heard = (s: number, more: Partial<Heard> = {}) => signal.set({ down: null, heard: new Map([["p", one(s, more)]]), sharing: new Map([["p", "sharing"]]), complete: true });

beforeEach(() => { clock.ms = NOW; heard(2990); });

test("someone heard a moment ago is where they are", () => {
  expect(whereabouts(week, track, NOW, true)).toEqual({ line: "away", age: "Just now" });
});

test("an old position says how old it is", () => {
  heard(2700);
  expect(whereabouts(week, track, NOW, true).age).toBe("5 min ago");
});

test("now is told from the newest position, whatever the record of the day still says", () => {
  const nothing: Track = { person: person("p"), legs: [] }, places = weekOf({ ...NONE, places: [kept("pier", [0.02, 0])] }, null);
  // The record ends at home, forty minutes ago.
  const behind = tracksOf([stay("p", "home", 0, 600, line[0])], [], () => undefined)[0]!;
  heard(2990, { place: [0.005, 0] });
  expect(whereabouts(places, behind, NOW, true)).toEqual({ line: "Seen just now", age: "" });
  expect(whereabouts(places, nothing, NOW, true).line).toBe("Seen just now");
  heard(2990, { place: [0.005, 0], driving: true });
  expect(whereabouts(places, behind, NOW, true)).toEqual({ line: "Driving", age: "Just now" });
  heard(1200, { driving: true });
  expect(whereabouts(places, track, NOW, true).line).toMatch(/^Driving, left home at /);
  // 40 m from the pier is at the pier, and 100 m is not.
  heard(2990, { place: [0.02036, 0] });
  expect(whereabouts(places, behind, NOW, true).line).toBe("The pier");
  heard(2990, { place: [0.0209, 0] });
  expect(whereabouts(places, behind, NOW, true).line).toBe("Seen just now");
});

test("the stay a record ends on goes on only while the newest position is still there", () => {
  const behind = dayOf(2400);
  expect(lived(behind).legs.at(-1)!.to).toBeGreaterThan(at(2990));
  expect([whereAt(behind, at(2700)), whereabouts(week, behind, at(2700), false).line]).toEqual([line[1], "away"]);
  heard(2990, { place: [0.03, 0] });
  expect([whereAt(behind, at(2700)), whereabouts(week, behind, at(2700), false).line]).toEqual([null, "Not worked out yet"]);
  // Yesterday is over: that they are at the same point again today says nothing of last night.
  const DAY = 86_400, before = tracksOf([stay("p", "away", 1800 - DAY, 2400 - DAY, line[1])], [], () => undefined)[0]!;
  heard(2990);
  expect(lived(before)).toBe(before);
});

test("a silence longer than the record runs behind is one nobody saw, though they are at the same point after it", () => {
  const behind = dayOf(2400);
  clock.ms = at(2400 + 3601);
  heard(2400 + 3600, { place: line[1]! });
  expect(lived(behind).legs.at(-1)!.to).toBe(at(6000) + 1);
  heard(2400 + 3601, { place: line[1]! });
  expect(lived(behind)).toBe(behind);
  const say = (s: number) => whereabouts(week, behind, at(s), false).line;
  expect([whereAt(behind, at(2401)), say(2401), say(2402)]).toEqual([null, "Not seen at this time", "Not worked out yet"]);
});

test("the newest position decides over what the record says of the same moment", () => {
  expect([whereabouts(week, track, NOW, true).line, goesOn("p", track.legs[2]!)]).toEqual(["away", true]);
  // Some 600 m from the place the record still has them at.
  heard(2990, { place: [0.0154, 0] });
  expect([whereabouts(week, track, NOW, true), goesOn("p", track.legs[2]!)]).toEqual([{ line: "Seen just now", age: "" }, null]);
  // They are gone from there, and when they left is not known.
  expect(whereabouts(week, track, NOW, false)).toEqual({ line: "away", age: expect.stringMatching(/^From \d\d:\d\d, end unknown$/) });
});

test("the age is told wherever the position is", () => {
  heard(600, { driving: true });
  expect(told(whereabouts(week, { person: person("p"), legs: [] }, NOW, true))).toBe("Driving · 40 min ago");
  heard(2990, { place: [0.03, 0] });
  expect(told(whereabouts(week, track, NOW, true))).toBe("Seen just now");
});

test("of a day that was not read whole nothing is said to be unseen", () => {
  const none: Track = { person: person("p"), legs: [] };
  const say = (part: Part) => whereabouts(today(part), none, at(1200), false).line;
  expect((["unread", "partly", "waits", "unserved", "whole"] as const).map(say)).toEqual(["Can't check right now", "Can't check right now", "", "", "Not worked out yet"]);
});

test("a place has no name until the places are read, and one that is not among them is given by its own", () => {
  const read = (places: Part) => weekOf({ ...NONE, places: [kept("pier", [0, 0])] }, null, { places, coming: "whole", failed: [] });
  expect((["waits", "unread", "partly", "whole"] as const).map((p) => read(p).nameOf("place-2"))).toEqual([null, null, null, "place-2"]);
  expect(read("partly").nameOf("pier")).toBe("The pier");
});

test("in a gap nobody is said to be anywhere, and the record leaves it empty", () => {
  const gone = tracksOf([stay("p", "home", 0, 600, line[0]), stay("p", "away", 1800, 3600, line[1])], [], () => undefined)[0]!;
  expect(whereabouts(week, gone, at(1200), false)).toEqual({ line: "Not seen at this time", age: "" });
  expect(whereAt(gone, at(1200))).toBeNull();
  expect(known(gone).map((l) => [l.from, l.to])).toEqual([[at(0), at(600)], [at(1800), at(3600)]]);
});

test("once the signal has gone, nothing later than the last position is told", () => {
  heard(1000, { stale: true });
  expect(lostSince("p")).toBe(at(1000));
  expect(known(track).map((l) => l.kind)).toEqual(["stay", "trip"]);
  const [, trip] = track.legs;
  expect(legName(week, trip!, at(1000))).not.toContain("away");
  expect(spanOf(trip!, at(1000), false)).toContain("last seen");
  expect(whereabouts(week, track, NOW, true).line).toContain("No signal since");
  expect(whereabouts(week, track, NOW, false).line).not.toContain("away");
});

test("when positions cannot be read, nobody is anywhere", () => {
  signal.set({ ...signal.get(), down: at(1000) });
  expect(whereabouts(week, track, NOW, true).line).toBe("Can't check right now");
  expect(whereNow(track, NOW)).toBeNull();
  expect(whereAt(track, at(2000))).toBeNull();
  expect(allPlaced(at(2000))).toBe(false);
  expect(known(track)).toHaveLength(2);
});

test("nobody is anywhere today before a position of theirs is read", () => {
  signal.set({ down: null, heard: new Map(), sharing: null, complete: true });
  expect(whereabouts(week, track, NOW, true)).toEqual({ line: "", age: "" });
  signal.set({ down: null, heard: new Map(), sharing: new Map([["p", "sharing"]]), complete: true });
  expect(whereabouts(week, track, NOW, true).line).toBe("Can't check right now");
  expect(whereabouts(week, track, at(2000), false).line).toBe("Can't check right now");
  expect(whereNow(track, NOW)).toBeNull();
  expect(known(track)).toEqual([]);
  expect(allPlaced(NOW)).toBe(false);
});

test("that nobody is at a place is said only when the list names everyone", () => {
  expect(allPlaced(NOW)).toBe(true);
  signal.set({ ...signal.get(), complete: false });
  expect(allPlaced(NOW)).toBe(false);
});

test("the day is followed no further than the newest position, even while the signal holds", () => {
  heard(1200, { driving: true });
  expect(known(track)).toHaveLength(2);
  expect(whereabouts(week, track, NOW, true).line).toContain("Driving");
  expect(whereNow(track, NOW)!.at).toEqual(fix(1200).place);
  expect(whereAt(track, at(2000))).toEqual(fix(1200).place);
  expect(placed("p", NOW + 1)).toBe(false);
});

const met = (ids: string[], from: number, to: number): Together => ({ id: ids.join(), people: ids.map(person), place: { id: "home", name: "home" }, since: iso(from), until: iso(to) });
const day = (s: number) => ({ date: local(s), part: "whole" as const, stays: ["p", "o", "r"].map((id) => stay(id, "home", s, s + 60)), trips: [], together: [met(["p", "o"], s, s + 60), met(["p", "o", "r"], s, s + 60)] });

test("someone who does not share now is on no day, and in no company", () => {
  const left = weekOf({ ...NONE, days: [day(-86_400), day(0)] }, ["o", "r"].map(person));
  for (const n of [-1, 0]) {
    expect(left.tracks(n).map((tr) => tr.person.id)).toEqual(["o", "r"]);
    expect(left.day(n).together.map((g) => g.people.map((p) => p.id))).toEqual([["o", "r"]]);
  }
});

test("everyone who shares is there today with nothing recorded of their day, and on no other day", () => {
  const live = weekOf(NONE, [person("p"), person("o")]);
  expect(live.tracks(0)).toEqual([{ person: person("p"), legs: [] }, { person: person("o"), legs: [] }]);
  expect(live.tracks(-1)).toEqual([]);
  heard(2990);
  expect(whereNow(live.tracks(0)[0]!, NOW)!.at).toEqual(fix(2990).place);
});

test("a day that was read stays that day's once the next has begun", () => {
  const read = weekOf({ ...NONE, days: [day(0)] }, null);
  expect([read.tracks(0).length, read.tracks(-1).length]).toEqual([3, 0]);
  clock.ms += 86_400_000;
  expect([read.tracks(0).length, read.tracks(-1).length]).toEqual([0, 3]);
});

test("a stay is not said to go on once it cannot be told", () => {
  expect(spanOf(track.legs[2]!, NOW - 1000, true)).toContain("Since");
  expect(spanOf(track.legs[2]!, NOW - 1000, false)).toContain("last seen");
});

test("people were together only as far as each one's positions reach", () => {
  const { together } = weekOf({ ...NONE, days: [{ ...day(0), together: [met(["p", "o", "r"], 600, 1800)] }] }, null).day(0);
  const last = (seconds: Record<string, number>) => signal.set({ down: null, sharing: null, complete: true, heard: new Map(Object.entries(seconds).map(([id, s]) => [id, one(s)])) });
  const seen = () => knownTogether({ together }).map((g) => [g.people.map((p) => p.id).join(""), g.until]);
  last({});
  expect(seen()).toEqual([]);
  last({ p: 2400, o: 2500, r: 300 });
  expect(seen()).toEqual([["po", at(2400)]]);
  last({ p: 1200, o: 900 });
  expect(seen()).toEqual([["po", at(900)]]);
  expect(knownTogether({ together: [{ ...together[0]!, from: at(-86_400), to: at(-80_000) }] })[0]!.people).toHaveLength(3);
});
