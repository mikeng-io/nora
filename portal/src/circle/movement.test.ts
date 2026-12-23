import { expect, test } from "vitest";
import type { LngLat, Stay, Trip } from "../api/proposed";
import { legAt, liveAt, metres, placeAt, runAt, seenAt, tracksOf, type Heard } from "./movement";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const iso = (s: number) => new Date(T0 + s * 1000).toISOString();
const line: LngLat[] = [[114.15, 22.28], [114.16, 22.28], [114.18, 22.28]];
const stations = [{ name: "West", at: line[0]! }, { name: "Middle", at: line[1]! }, { name: "East", at: line[2]! }];
const person = { id: "p", name: "P" };
const stay = (place: string, from: number, to: number): Stay => ({ id: `${place}${from}`, person, place: { id: place, name: place }, since: iso(from), until: iso(to), coordinate: null });
const trip = (kind: Trip["kind"], from: number, to: number, way = line): Trip => ({
  id: `trip${from}`, person, from_place: { id: "home", name: "home" }, to_place: null, since: iso(from), until: iso(to), kind,
  line: way.map(([longitude, latitude]) => ({ latitude, longitude })), stations: kind === "train" ? stations : [],
});
const at = (s: number) => T0 + s * 1000;
/** Home for ten minutes, away for half an hour after twenty minutes on the way. They come newest first, as Nora lists them. */
const track = (kind: Trip["kind"]) => tracksOf([stay("away", 1800, 3600), stay("home", 0, 600)], [trip(kind, 600, 1800)], (id) => (id === "home" ? { at: line[0]!, radius_m: 60 } : undefined))[0]!;

test("a day is told oldest first, and a stay with no known point is where the trip before it ended", () => {
  expect(track("driving").legs.map((l) => l.kind)).toEqual(["stay", "trip", "stay"]);
  expect(placeAt(track("driving"), at(2000))).toEqual(line[2]);
});

test("nobody is anywhere before the first record, in a gap or after the last", () => {
  const [day] = tracksOf([stay("home", 600, 1200), stay("home", 2400, 3000)], [], () => ({ at: line[0]!, radius_m: null }));
  expect([0, 599, 1200, 1800, 2399, 3000].map((s) => [legAt(day!, at(s)), placeAt(day!, at(s))])).toEqual(Array(6).fill([undefined, null]));
  expect([600, 1199, 2400].map((s) => placeAt(day!, at(s)))).toEqual(Array(3).fill(line[0]));
});

test("a trip whose line is not told is drawn nowhere", () => {
  const [day] = tracksOf([], [trip("unknown", 0, 600, [])], () => undefined);
  expect([legAt(day!, at(300))?.kind, placeAt(day!, at(300))]).toEqual(["trip", null]);
});

/** A position taken at `s`, half a minute after the one before, and had by the page `late` seconds later. */
const heard = (tr: ReturnType<typeof track>, s: number, late = 0, stale = false): Heard => {
  const fix = (when: number) => ({ at: at(when), place: placeAt(tr, at(when))! });
  return { ...fix(s), from: fix(s - 30), since: at(s + late), stale, driving: false };
};

test("a driver travels to the newest position, never past it, however late it came", () => {
  const tr = track("driving"), l = legAt(tr, at(1200))!;
  const newest = heard(tr, 1200, 12);
  const drawn = (s: number) => metres(line[0]!, liveAt(tr, at(s), newest).at);
  expect(drawn(1212)).toBeCloseTo(runAt(l, at(1170)), 0);
  expect(drawn(1227)).toBeGreaterThan(drawn(1212));
  expect(drawn(1242)).toBeCloseTo(runAt(l, at(1200)), 0);
  expect(liveAt(tr, at(3000), newest)).toMatchObject({ at: newest.place, moment: newest.at, ahead: null });
});

test("without a signal the picture rests at the last position received", () => {
  const tr = track("driving");
  const last = heard(tr, 1000, 0, true);
  expect(liveAt(tr, at(1001), last)).toEqual({ at: last.place, moment: last.at, run: null, ahead: null, guess: false });
});

test("a rider is worked out to the next station and no further", () => {
  const tr = track("train"), l = legAt(tr, at(700))!;
  const drawn = (s: number) => liveAt(tr, at(s), heard(tr, 700));
  expect(drawn(900)).toMatchObject({ guess: true });
  expect(drawn(900).run).toBeGreaterThan(runAt(l, at(700)));
  expect(drawn(1700).run).toBeCloseTo(l.stops[1]!.run, 0);
});

test("a ride that the position does not lie on is withdrawn, and the picture goes to the position", () => {
  const tr = track("train"), newest = heard(tr, 700);
  const beside = (m: number): LngLat => [newest.place[0], newest.place[1] + m / 111_320];
  expect(liveAt(tr, at(900), { ...newest, place: beside(150) }).guess).toBe(true);
  expect(liveAt(tr, at(900), { ...newest, place: beside(260) })).toMatchObject({ guess: false, run: null, at: beside(260) });
});

test("a train waits at the next station until its time there is over", () => {
  const l = legAt(track("train"), at(900))!;
  const middle = l.stops[1]!.run;
  expect(runAt(l, at(1100))).toBeCloseTo(middle, 0);
  expect(runAt(l, at(1190))).toBeCloseTo(middle, 0);
  expect(runAt(l, at(1300))).toBeGreaterThan(middle);
  expect(seenAt(l, at(900)).name).toBe("West");
  expect(seenAt(l, at(1150)).name).toBe("Middle");
});
