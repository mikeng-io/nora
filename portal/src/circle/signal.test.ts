import { onlineManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Schemas, ThreadItem } from "../api/client";
import type { LngLat, MapPlace, Person } from "../api/proposed";
import { known, knownTogether, weekOf, type Part } from "./data";
import { placeAt, type Heard, type Staying, type Track } from "./movement";
import { DAYS } from "../api/queries";
import { allPlaced, daysAgain, lostSince, placed, signal, whereAt, whereNow } from "./signal";
import { legName, spanOf, told, whereabouts } from "./words";
import { setMoving } from "../thread/pace";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const at = (s: number) => T0 + s * 1000;
const iso = (s: number) => new Date(at(s)).toISOString();
const clock = vi.hoisted(() => ({ ms: Date.parse("2026-12-20T14:50:00Z") }));
vi.mock("../now", () => ({ nowMs: () => clock.ms, now: () => new Date(clock.ms), pace: () => 1 }));
const NOW = at(3000);

const person = (id: string): Person => ({ id, name: id });
const sharer = (id: string) => ({ person: person(id), newest: null });
const named = (name: string) => ({ id: name, name, kind: null });
const coordinate = ([longitude, latitude]: LngLat) => ({ latitude, longitude, accuracy_m: null });
const line: LngLat[] = [[0, 0], [0.01, 0]];
const stay = (who: string, place: string, from: number, to: number, point = line[0]!): Schemas["Stay"] =>
  ({ id: `${who}${from}`, person: person(who), place: named(place), point: coordinate(point), since: iso(from), until: iso(to), previously_seen_at: null });
const way: Schemas["Trip"] = {
  id: "t", person: person("p"), from_place: named("home"), to_place: named("away"), since: iso(600), until: iso(1800), previously_seen_at: null, guesses: null, kind: "unknown",
  line: [600, 900, 1200, 1500, 1800].map((s) => ({ ...coordinate([(0.01 * (s - 600)) / 1200, 0]), taken_at: iso(s) })),
};
const kept = (id: string, point: LngLat): MapPlace => ({ id, name: `The ${id}`, kind: "saved", people: [], unit: null, unit_primary: true, room: { id: "r", name: "Room" }, note: null, saved_by: null, saved_at: null, coordinate: { latitude: point[1], longitude: point[0] }, at: point, radius_m: 60, revision: null });
const NONE = { places: [] as MapPlace[], events: [] as ThreadItem[], days: [] };
const local = (s: number) => { const d = new Date(at(s)); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-"); };
const today = (part: Part) => weekOf({ ...NONE, days: [{ date: local(0), part, stays: [], trips: [], together: [] }] }, null);
const week = today("whole");
/** Home until ten past, on the road until half past, then away up to `end`, where the record ends. */
const recorded = (end = 2400) => ({ date: local(0), part: "whole" as const, stays: [stay("p", "away", 1800, end, line[1]), stay("p", "home", 0, 600)], trips: [way], together: [] });
/** That day with where they are now. */
const dayWith = (newest: Heard | null, end?: number) => weekOf({ ...NONE, days: [recorded(end)] }, [{ person: person("p"), newest }]).tracks(0)[0]!;
/** In a stay since then, at a place as Nora names it. */
const inStay = (since: number, id: string | null = "away", name = id): Pick<Heard, "stay" | "where"> => ({ stay: { since: at(since), atLeast: false }, where: name ? { id, name } : null });
const AWAY = inStay(1800);
const track = weekOf({ ...NONE, days: [recorded(3600)] }, null).tracks(0)[0]!;
const fix = (s: number) => ({ at: at(s), place: placeAt(track, at(s))! });
const one = (s: number, more: Partial<Heard> = {}): Heard => ({ ...fix(s), stale: false, driving: false, where: null, stay: null, ...more });
/** Their newest position, as every page has it. */
const heard = (s: number, more: Partial<Heard> = {}) => { const newest = one(s, more); signal.set({ down: null, heard: new Map([["p", newest]]), sharing: new Map([["p", "sharing"]]), complete: true }); return newest; };
const nobody: Track = { person: person("p"), legs: [] };

beforeEach(() => { clock.ms = NOW; heard(2990); });
afterEach(() => void vi.useRealTimers());

test("where someone is now and since when is told from their newest position, whatever the record of the day says", () => {
  const places = weekOf({ ...NONE, places: [kept("pier", [0.02, 0])] }, null);
  const says = (more: Partial<Heard>, s = 2990) => { heard(s, more); return [track, nobody].map((tr) => told(whereabouts(places, tr, NOW, true))); };
  const both = (text: unknown) => [text, text];
  expect(says(AWAY)).toEqual(both("At away · 20 min · Seen just now"));
  expect(says(AWAY, 2700)).toEqual(both(expect.stringMatching(/ · Seen 5 min ago$/)));
  // Kept by another circle, or on no map, a place has no name for the viewer.
  expect(says({ ...AWAY, where: null })).toEqual(both("In one place · 20 min · Seen just now"));
  expect(says(inStay(-2 * 86_400))).toEqual(both(expect.stringMatching(/^At away · 2 d · /)));
  expect(says({ ...AWAY, stay: { since: at(-3600), atLeast: true } })).toEqual(both(expect.stringMatching(/^At away · at least 1 h 50 min · /)));
  expect(says(inStay(1800, "pier", "Old pier"))).toEqual(both(expect.stringMatching(/^At The pier · /)));
  // In no stay, or in one that could not be told, they are where Nora says that the position lies.
  for (const stay of [null, undefined]) {
    expect(says({ stay, where: { id: "pier", name: "The pier" } })).toEqual(both("At The pier · Just now"));
    expect(says({ stay })).toEqual(both("Seen just now"));
  }
  // An old position counts up no more.
  expect(says({ ...AWAY, stale: true }, 600)).toEqual(both(expect.stringMatching(/^No signal since \d\d:10 · 40 min ago$/)));
  expect(says({ ...AWAY, stale: true }, 600 - 480 * 60)).toEqual(both(expect.stringMatching(/ · 8 h 40 min ago$/)));
  expect(says({ ...AWAY, driving: true }, 600)).toEqual(both("Driving · 40 min ago"));
});

test("the stay a record ends on goes on up to the newest position that is in it, and no further", () => {
  const day = dayWith(heard(2990, AWAY));
  expect(day.legs.map((l) => [l.kind, l.from, l.to, l.on])).toEqual([["stay", at(0), at(600), false], ["trip", at(600), at(1800), false], ["stay", at(1800), at(2990) + 1, true]]);
  expect([whereAt(day, at(2700)), whereabouts(week, day, at(2700), false).line, spanOf(day.legs[2]!, at(2990), ["p"])]).toEqual([line[1], "away", expect.stringMatching(/^Since \d\d:30$/)]);
  // They left, and the record holds when they were last there.
  const gone = dayWith(heard(2990));
  expect([gone.legs[2]!.to, whereAt(gone, at(2700)), whereabouts(week, gone, at(2700), false).line]).toEqual([at(2400), null, "Not worked out yet"]);
  // Whether they did cannot be told.
  const unsure = dayWith(heard(2990, { stay: undefined }));
  expect([unsure.legs[2]!.to, spanOf(unsure.legs[2]!, at(2990), ["p"])]).toEqual([at(2400), expect.stringMatching(/, last seen /)]);
});

test("a stay the record has nothing of yet is told by the position alone, today's part of it on today", () => {
  const legs = (now: Partial<Heard>, days = [] as ReturnType<typeof recorded>[]) => weekOf({ ...NONE, days }, [{ person: person("p"), newest: heard(2990, now) }]).tracks(0)[0]!.legs;
  expect(legs(AWAY)).toEqual([expect.objectContaining({ from: at(1800), to: at(2990) + 1, name: "away", at: line[1], on: true })]);
  const [since] = legs(inStay(-86_400));
  expect([new Date(since!.from).getHours(), since!.from > at(-86_400), spanOf(since!, at(2990), ["p"])]).toEqual([0, true, expect.stringMatching(/^Since Sat /)]);
  expect(legs({})).toEqual([]);
});

test("what is known of now changes nothing of a day gone by", () => {
  const DAY = 86_400, before = { ...recorded(), date: local(-DAY), stays: [stay("p", "away", 1800 - DAY, 2400 - DAY, line[1])], trips: [] };
  const [then] = weekOf({ ...NONE, days: [before, recorded()] }, [{ person: person("p"), newest: heard(2990, inStay(1800 - DAY)) }]).tracks(-1);
  expect(then!.legs.map((l) => [l.to, l.on])).toEqual([[at(2400 - DAY), false]]);
});

test("of a day that was not read whole nothing is said to be unseen", () => {
  const none: Track = { person: person("p"), legs: [] };
  const say = (part: Part) => whereabouts(today(part), none, at(1200), false).line;
  expect((["unread", "partly", "waits", "unserved", "whole"] as const).map(say)).toEqual(["Can't check right now", "Can't check right now", "", "", "Not worked out yet"]);
});

test("what is coming stands in the order it begins, and what began before today stays while it goes on", () => {
  const plan = (id: string, event: Partial<ThreadItem["event"] & object>) => ({ id, text: id, people: [], offer: null, event: { since: null, until: null, date: null, part_of_day: null, places: [], created_by: null, ...event } }) as unknown as ThreadItem;
  const events = [
    plan("later", { since: iso(3500) }), plan("morning", { date: local(86_400), part_of_day: "morning" }), plan("that day", { date: local(86_400) }), plan("tomorrow", { since: iso(86_400 + 3500) }),
    plan("over", { since: iso(-86_400), until: iso(-80_000) }), plan("still on", { since: iso(-86_400), until: iso(3500) }), plan("no day", {}),
  ];
  expect(weekOf({ ...NONE, events }, null).events.map((c) => [c.event.thread, c.day])).toEqual([["still on", -1], ["later", 0], ["that day", 1], ["morning", 1], ["tomorrow", 1]]);
});

test("in a gap nobody is said to be anywhere, and the record leaves it empty", () => {
  const gone = weekOf({ ...NONE, days: [{ ...recorded(3600), trips: [] }] }, null).tracks(0)[0]!;
  expect(whereabouts(week, gone, at(1200), false)).toEqual({ line: "Not seen at this time", age: "" });
  expect(whereAt(gone, at(1200))).toBeNull();
  expect(known(gone).map((l) => [l.from, l.to])).toEqual([[at(0), at(600)], [at(1800), at(3600)]]);
  // Nor in one between a stay and a trip: a pause of sharing comes to the page as a quiet phone does, and what was paused is not told.
  const later = { ...way, since: iso(1200), line: way.line!.filter((p) => p.taken_at >= iso(1200)) };
  const paused = weekOf({ ...NONE, days: [{ ...recorded(3600), trips: [later] }] }, null).tracks(0)[0]!;
  expect([whereabouts(week, paused, at(900), false), whereAt(paused, at(900)), whereAt(paused, at(1200))]).toEqual([{ line: "Not seen at this time", age: "" }, null, [0.005, 0]]);
});

test("once the signal has gone, nothing later than the last position is told", () => {
  heard(1000, { stale: true });
  expect(lostSince("p")).toBe(at(1000));
  expect(known(track).map((l) => l.kind)).toEqual(["stay", "trip"]);
  const [, trip] = track.legs;
  expect(legName(week, trip!, at(1000))).not.toContain("away");
  expect(spanOf(trip!, at(1000), ["p"])).toContain("last seen");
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
  // Nor in the stay that today began with.
  const night = new Date(at(0)).setHours(0, 0, 0, 0) - T0;
  expect([track, { ...track, legs: [{ ...track.legs[0]!, from: T0 + night }] }].map(known)).toEqual([[], []]);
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

test("whoever moves is drawn on the way to their newest position, and told by it; without movement they are at it", () => {
  const drawn = (s: number) => whereNow(track, at(s))!, east = (s: number) => drawn(s).at[0];
  /** Looked at every second, a position each 45 seconds and there three seconds later. */
  const watch = (from: number, to: number) => { for (let s = from; s <= to; s++) { if ((s - 648) % 45 === 0) heard(s - 3, { driving: true }); drawn(s); } };
  watch(648, 800);
  expect(east(800)).toBeLessThan(fix(780).place[0]);
  expect(east(800)).toBeCloseTo(fix(drawn(800).moment / 1000 - T0 / 1000).place[0], 5);
  expect([drawn(800).moment < at(760), drawn(800).ahead![0] > east(800)]).toEqual([true, true]);
  expect(whereabouts(week, track, at(800), true)).toEqual({ line: "Driving", age: "Just now" });
  setMoving(false);
  expect(drawn(801)).toEqual({ at: fix(780).place, moment: at(780), ahead: null });
  setMoving(true);
  // Nothing is kept of whoever stopped sharing: once they share again they are where they are seen.
  watch(828, 900);
  signal.set({ ...signal.get(), heard: new Map() });
  expect(whereNow(track, at(901))).toBeNull();
  heard(900);
  expect(drawn(902).at).toEqual(fix(900).place);
});

const met = (ids: string[], from: number, to: number): Schemas["TimeTogether"] => ({ id: ids.join(), people: ids.map(person), place: named("home"), since: iso(from), until: iso(to) });
const day = (s: number) => ({ date: local(s), part: "whole" as const, stays: ["p", "o", "r"].map((id) => stay(id, "home", s, s + 60)), trips: [], together: [met(["p", "o"], s, s + 60), met(["p", "o", "r"], s, s + 60)] });

test("someone who does not share now is on no day, and in no company", () => {
  const left = weekOf({ ...NONE, days: [day(-86_400), day(0)] }, ["o", "r"].map(sharer));
  for (const n of [-1, 0]) {
    expect(left.tracks(n).map((tr) => tr.person.id)).toEqual(["o", "r"]);
    expect(left.day(n).together.map((g) => g.people.map((p) => p.id))).toEqual([["o", "r"]]);
  }
  // On any day they stand in the order that they have now.
  expect(weekOf({ ...NONE, days: [day(-86_400)] }, ["r", "p", "o"].map(sharer)).tracks(-1).map((tr) => tr.person.id)).toEqual(["r", "p", "o"]);
});

test("everyone who shares is there today with nothing recorded of their day, and on no other day", () => {
  const live = weekOf(NONE, ["p", "o"].map(sharer));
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

/** Who is together today, as far as when: each with the stay they are in now and where, and the stays that the record has of them. */
type There = Record<string, { now: Staying; at?: LngLat; had: [place: "home" | "away", from: number, to: number][] }>;
const metToday = (people: There, met: Schemas["TimeTogether"][]) => weekOf(
  { ...NONE, days: [{ ...recorded(), stays: Object.entries(people).flatMap(([id, { had }]) => had.map(([place, from, to]) => stay(id, place, from, to, place === "home" ? line[0] : line[1]))), trips: [], together: met }] },
  Object.entries(people).map(([id, { now, at = line[0]! }]) => ({ person: person(id), newest: one(2990, { stay: now, place: at }) })),
).day(0).together;
const together = (...of: Parameters<typeof metToday>) => metToday(...of).map((g) => [g.people.map((p) => p.id).join(""), g.on, g.to]);
const HOME = { since: at(0), atLeast: false };

test("people are together until now where all of them are still in the stay that their record ends on", () => {
  const [p, o]: ["home", number, number][][] = [[["home", 0, 1200]], [["home", 0, 1800]]];
  expect(together({ p: { now: HOME, had: p! }, o: { now: HOME, had: o! } }, [met(["p", "o"], 0, 1200)])).toEqual([["po", true, Infinity]]);
  expect(together({ p: { now: HOME, had: p! }, o: { now: null, had: o! } }, [met(["p", "o"], 0, 1200)])).toEqual([["po", false, at(1200)]]);
  // Somebody else came after twenty minutes: the two alone ended then, and the three go on.
  const long: ["home", number, number][] = [["home", 0, 2400]];
  expect(together({ p: { now: HOME, had: long }, o: { now: HOME, had: long }, r: { now: { ...HOME, since: at(1200) }, had: [["home", 1200, 2400]] } }, [met(["p", "o", "r"], 1200, 2400), met(["p", "o"], 0, 1200)])).toEqual([["po", false, at(1200)], ["por", true, Infinity]]);
});

test("a meeting that is over stays over, whatever stays its people are in now and however little the record has of them", () => {
  const cafe: ["home", number, number][] = [["home", 0, 1200]], over = [["po", false, at(1200)]], then = [met(["p", "o"], 0, 1200)], later = { since: at(2000), atLeast: false };
  // Each has gone somewhere else, of which the record has nothing yet.
  expect(together({ p: { now: later, at: line[1], had: cafe }, o: { now: later, at: [0.02, 0], had: cafe } }, then)).toEqual(over);
  // One has gone, or has gone and come back, and the other stays, whether or not the record goes on for them.
  for (const end of [1200, 2400]) for (const at of [line[1]!, line[0]!]) {
    expect(together({ p: { now: HOME, had: [["home", 0, end]] }, o: { now: later, at, had: cafe } }, then)).toEqual(over);
  }
  // Both have gone on to one place: that is another meeting, told once the record has it.
  const both = (more: ["away", number, number][]) => ({ now: later, at: line[1]!, had: [...cafe, ...more] });
  expect(together({ p: both([]), o: both([]) }, then)).toEqual(over);
  expect(together({ p: both([["away", 2000, 2400]]), o: both([["away", 2000, 2600]]) }, [met(["p", "o"], 2000, 2400), ...then])).toEqual([...over, ["po", true, Infinity]]);
  // Nor does one go on that the record of stays, which may not have been read, does not bear out, or whose people now stand at two places.
  expect(together({ p: { now: HOME, had: [] }, o: { now: HOME, had: [] } }, then)).toEqual(over);
  expect(together({ p: { now: HOME, had: cafe }, o: { now: HOME, at: line[1], had: [["away", 0, 1200]] } }, then)).toEqual(over);
});

test("a time together that was going on at midnight is told since the last of them came, and any other since it began", () => {
  const night = (new Date(at(0)).setHours(0, 0, 0, 0) - T0) / 1000;
  const begun = (from: number, came: [number, number]) => {
    const [p, o] = came.map((since) => ({ now: { ...HOME, since: at(since) }, had: [["home", from, 2400] as ["home", number, number]] }));
    return metToday({ p: p!, o: o! }, [met(["p", "o"], from, 2400)]).map((g) => spanOf(g, at(2990), ["p"]))[0];
  };
  expect(begun(night, [night - 7200, night - 2700])).toBe("Since Sat 23:15");
  // Somebody who was there too left only at ten past.
  expect(begun(600, [night - 7200, 0])).toBe(`Since ${new Date(at(600)).toTimeString().slice(0, 5)}`);
});

test("a stay is not said to go on once somebody in it cannot be told of", () => {
  const { legs } = dayWith(heard(2990, AWAY)), says = (who: string[]) => spanOf(legs[2]!, at(2990), who);
  expect([says(["p"]), says(["p", "o"])]).toEqual([expect.stringContaining("Since"), expect.stringContaining("last seen")]);
  heard(2990, { ...AWAY, stale: true });
  expect(says(["p"])).toContain("last seen");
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

test("changes that come faster than a day is read keep no read from ending, are read once a minute, and the last is not lost", async () => {
  vi.useFakeTimers();
  onlineManager.setOnline(true);
  const client = new QueryClient(), today = [...DAYS, "2026-12-20"], again = daysAgain(client);
  let [changed, begun, ended, cancelled] = [0, 0, 0, 0];
  const LONG = 5_000;
  const read = new QueryObserver(client, { queryKey: [...today, "stays"], staleTime: Infinity, queryFn: async ({ signal }) => { const had = changed; begun++; signal.addEventListener("abort", () => cancelled++); await new Promise((r) => setTimeout(r, LONG)); ended++; return had; } });
  const off = read.subscribe(() => {});
  await vi.advanceTimersByTimeAsync(LONG);
  expect([begun, ended]).toEqual([1, 1]);
  for (let i = 0; i < 20; i++) { changed++; again.read(today); await vi.advanceTimersByTimeAsync(1_000); }
  expect([begun, ended, client.getQueryData([...today, "stays"])]).toEqual([2, 2, 1]);
  await vi.advanceTimersByTimeAsync(60_000);
  expect([begun, ended, client.getQueryData([...today, "stays"])]).toEqual([3, 3, 20]);
  await vi.advanceTimersByTimeAsync(600_000);
  expect(begun).toBe(3);
  // One that comes during the read that a page began by itself is read after it.
  void client.refetchQueries({ queryKey: today });
  changed++;
  again.read(today);
  await vi.advanceTimersByTimeAsync(LONG);
  expect([begun, ended]).toEqual([4, 4]);
  changed++;
  await vi.advanceTimersByTimeAsync(60_000 + LONG);
  expect([begun, client.getQueryData([...today, "stays"])]).toEqual([5, 22]);
  again.read(today);
  again.end();
  off();
  await vi.advanceTimersByTimeAsync(120_000);
  expect([begun, cancelled]).toEqual([5, 0]);
});
