import { expect, test } from "vitest";
import type { LngLat, MapDay } from "../api/proposed";
import { legAt, liveAt, metres, placeAt, runAt, seenAt, tracksOf, type Heard } from "./movement";

const T0 = Date.parse("2026-12-20T14:00:00Z");
const iso = (s: number) => new Date(T0 + s * 1000).toISOString();
const line: LngLat[] = [[114.15, 22.28], [114.16, 22.28], [114.18, 22.28]];
const stations = [{ name: "West", at: line[0]! }, { name: "Middle", at: line[1]! }, { name: "East", at: line[2]! }];
const day = (by: "road" | "train"): MapDay => ({
  date: iso(0), together: [], events: [],
  people: [{
    person: { id: "p", name: "P" },
    segments: [
      { kind: "stay", place: "home", from: iso(0), to: iso(600) },
      { kind: "trip", by, line, stations: by === "train" ? stations : [], from_place: "home", to_place: "away", from: iso(600), to: iso(1800) },
      { kind: "stay", place: "away", from: iso(1800), to: iso(3600) },
    ],
  }],
});
const track = (by: "road" | "train") => tracksOf(day(by), (p) => (p === "home" ? line[0]! : null))[0]!;
const at = (s: number) => T0 + s * 1000;

test("a stay with no known place is where the trip before it ended", () => {
  expect(placeAt(track("road"), at(2000))).toEqual(line[2]);
});

/** A position taken at `s`, half a minute after the one before, and had by the page `late` seconds later. */
const heard = (tr: ReturnType<typeof track>, s: number, late = 0, stale = false): Heard => {
  const fix = (when: number) => ({ at: at(when), place: placeAt(tr, at(when))! });
  return { ...fix(s), from: fix(s - 30), since: at(s + late), stale };
};

test("a driver travels to the newest position, never past it, however late it came", () => {
  const tr = track("road"), l = legAt(tr, at(1200))!;
  const newest = heard(tr, 1200, 12);
  const drawn = (s: number) => metres(line[0]!, liveAt(tr, at(s), newest).at);
  expect(drawn(1212)).toBeCloseTo(runAt(l, at(1170)), 0);
  expect(drawn(1227)).toBeGreaterThan(drawn(1212));
  expect(drawn(1242)).toBeCloseTo(runAt(l, at(1200)), 0);
  expect(liveAt(tr, at(3000), newest)).toMatchObject({ at: newest.place, moment: newest.at, ahead: null });
});

test("without a signal the picture rests at the last position received", () => {
  const tr = track("road");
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

test("a train waits at the next station until its time there is over", () => {
  const l = legAt(track("train"), at(900))!;
  const middle = l.stops[1]!.run;
  expect(runAt(l, at(1100))).toBeCloseTo(middle, 0);
  expect(runAt(l, at(1190))).toBeCloseTo(middle, 0);
  expect(runAt(l, at(1300))).toBeGreaterThan(middle);
  expect(seenAt(l, at(900)).name).toBe("West");
  expect(seenAt(l, at(1150)).name).toBe("Middle");
});
