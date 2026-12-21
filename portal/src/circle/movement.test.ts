import { expect, test } from "vitest";
import type { LngLat, MapDay } from "../api/proposed";
import { FIX, legAt, liveAt, metres, placeAt, runAt, seenAt, tracksOf } from "./movement";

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

test("a driver is drawn behind the newest position, never ahead of it", () => {
  const tr = track("road"), l = legAt(tr, at(1200))!;
  for (let s = 700; s < 1750; s += 7) {
    const drawn = liveAt(tr, at(s), null)!;
    const heard = Math.floor(at(s) / FIX) * FIX;
    expect(metres(line[0]!, drawn.at)).toBeLessThanOrEqual(runAt(l, heard) + 1);
  }
});

test("without a signal the picture rests at the last position received", () => {
  const tr = track("road");
  const rest = liveAt(tr, at(1500), at(1000))!;
  expect(rest).toEqual({ at: liveAt(tr, at(1700), at(1000))!.at, ahead: null, guess: false });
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

test("a ride is shown as a guess", () => {
  expect(liveAt(track("train"), at(900), null)!.guess).toBe(true);
});
