import { expect, test } from "vitest";
import type { LngLat } from "../api/proposed";
import { metres, SILENCE, type Fix } from "./movement";
import { amid, BEND, MOST, playing, ROUND, start, step, take, usually, type Play } from "./play";

const S = 1000, FRAME = 16, M = 1 / 111_320;
/** A position so many metres along a straight road and beside it, taken after so many seconds. */
const fix = (seconds: number, x: number, y = 0): Fix => ({ at: seconds * S, place: [x * M, y * M] });
const x = ({ at }: { at: LngLat }) => at[0] / M;
type Frame = { now: number; play: Play; at: LngLat; moment: number; ahead: LngLat | null; pace: number };
/** Every frame up to a second, each position there three seconds after it was taken. */
function film(fixes: Fix[], until: number, behind = 54 * S, late = 3 * S): Frame[] {
  const frames: Frame[] = [], due = [...fixes];
  let play = start(due[0]!, due.shift()!.at + late);
  for (let now = play.now; now <= until * S; now += FRAME) {
    while (due[0] && due[0].at + late <= now) play = take(play, due.shift()!, now);
    play = step(play, now, behind);
    const live = playing(play), was = frames.at(-1);
    frames.push({ now, play, ...live, pace: was ? (metres(was.at, live.at) / FRAME) * S : 0 });
  }
  return frames;
}
const between = (frames: Frame[], from: number, to: number) => frames.filter((f) => f.now >= from * S && f.now < to * S);
/** Ten metres a second, seen every 45 seconds. */
const drive = Array.from({ length: 9 }, (_, i) => fix(i * 45, i * 450));
const drove = film(drive, 440);

test("on the way they never stand, go at their own pace to within a fifth, and settle one usual wait behind", () => {
  const paces = between(drove, 90, 340).map((f) => f.pace);
  expect(Math.min(...paces)).toBeGreaterThan(10 * (1 - BEND) - 0.01);
  expect(Math.max(...paces)).toBeLessThan(10 * (1 + BEND) + 0.01);
  for (const f of between(drove, 200, 340)) expect((f.now - f.play.head) / S).toBeCloseTo(54, 0);
  // The place shown is the place of the moment shown.
  for (const f of between(drove, 200, 340)) expect(x(f)).toBeCloseTo(f.moment / 100, 0);
});

test("where another place is told for the same moment, they are there, and what only wavers is let be", () => {
  const play = step(take(start(fix(0, 0), 3 * S), fix(45, 450), 48 * S), 49 * S, 54 * S);
  expect(metres(playing(take(play, fix(45, 450, 500), 50 * S)).at, fix(45, 450, 500).place)).toBeLessThan(1);
  expect(take(play, fix(45, 450, 10), 50 * S)).toBe(play);
});

test("with nothing more to play they come gently to a stand at the last position, and never go past the newest", () => {
  for (const f of drove) expect(x(f)).toBeLessThanOrEqual(Math.max(...drive.filter((d) => d.at + 3 * S <= f.now).map((d) => d.place[0])) / M + 1e-6);
  const end = drove.at(-1)!;
  expect([x(end), end.ahead]).toEqual([expect.closeTo(3600, 1), null]);
  expect(end.moment).toBeCloseTo(360 * S, -1);
});

test("they set off, change their pace and stop without a jerk", () => {
  // A stand of two minutes, then twice as fast.
  const frames = film([fix(0, 0), fix(45, 450), fix(90, 450), fix(135, 450), fix(180, 1350), fix(225, 2250)], 330);
  const jerks = frames.slice(1).map((f, i) => Math.abs(f.pace - frames[i]!.pace));
  expect(Math.max(...jerks)).toBeLessThan(0.15);
  expect(x(frames.at(-1)!)).toBeCloseTo(2250, 1);
});

test("a longer wait is played in the most that anybody is drawn behind", () => {
  const frames = film([fix(0, 0), fix(45, 450), fix(245, 2450)], 345), there = frames.findIndex((f) => f.now >= 248 * S);
  expect(x(frames[there - 1]!)).toBeCloseTo(450, 1);
  // They set off from where they stood.
  expect(x(frames[there]!)).toBeCloseTo(450, 0);
  expect(Math.max(...frames.slice(there).filter((f) => f.play.head < 245 * S).map((f) => f.now - f.play.head))).toBeLessThanOrEqual(MOST);
  expect(x(frames.at(-1)!)).toBeCloseTo(2450, 0);
});

test("they are at the newest position at once where nobody can have gone or could see them go", () => {
  const at = (now: number, play = start(fix(0, 0), 3 * S)) => step(play, now, 54 * S), next = (seconds: number, metres: number, play: Play) => x(playing(take(play, fix(seconds, metres), (seconds + 3) * S)));
  const seen = (seconds: number) => { let play = start(fix(0, 0), 3 * S); for (let s = 4; s <= seconds; s++) play = at(s * S, play); return play; };
  expect(x(playing(start(fix(0, 70), 3 * S)))).toBeCloseTo(70, 6);
  expect(next(45, 450, seen(47))).toBeCloseTo(0, 6);
  // After a silence, and over a distance that nobody goes in that time.
  expect(next(SILENCE / S + 1, 450, seen(SILENCE / S + 3))).toBeCloseTo(450, 6);
  expect(next(45, 5000, seen(47))).toBeCloseTo(5000, 6);
  // The page was away: at what it had, and at what is read as soon as it is back.
  const back = at(150 * S, take(seen(47), fix(45, 450), 48 * S));
  expect(x(playing(back))).toBeCloseTo(450, 6);
  expect(x(playing(take(back, fix(148, 1500), 151 * S)))).toBeCloseTo(1500, 6);
  expect(next(150, 1500, seen(47))).toBeCloseTo(1500, 6);
  // Nora has taken the newest back.
  expect(x(playing(take(back, fix(20, 200), 151 * S)))).toBeCloseTo(200, 6);
});

test("a corner is cut round, within a few metres of the straight lines, and the way ahead turns with it", () => {
  const frames = film([fix(0, 0), fix(45, 450), fix(90, 450, 450), fix(135, 450, 900)], 220), off = (f: Frame) => Math.min(Math.abs(f.at[1] / M), Math.abs(450 - x(f)));
  const most = Math.max(...frames.map(off));
  expect([most > 2, most <= ROUND / 4 + 0.01]).toEqual([true, true]);
  const turns = frames.filter((f) => f.ahead).map((f) => Math.atan2(f.ahead![1] - f.at[1], f.ahead![0] - f.at[0]));
  expect(Math.max(...turns.slice(1).map((a, i) => Math.abs(a - turns[i]!)))).toBeLessThan(0.05);
  // Where they stood at a corner until the next position came, it was passed, and is not cut any more.
  const stood = film([fix(0, 0), fix(45, 450), fix(130, 450, 850)], 230);
  expect(Math.max(...stood.map(off))).toBeLessThan(0.01);
});

test("a position that only wavers leads nowhere", () => {
  expect(film([fix(0, 0), fix(45, 9), fix(90, 2)], 140).every((f) => !f.ahead)).toBe(true);
  expect(between(drove, 90, 340).every((f) => f.ahead)).toBe(true);
});

test("how far behind everyone is played is learned from the last waits, and has an end", () => {
  const waits = (...seconds: number[]) => usually(seconds.map((s) => s * S)) / S;
  expect([waits(48, 47, 200, 48, 49), waits(17, 18, 18, 48), waits(100, 100)]).toEqual([54, 24, MOST / S]);
  expect(waits()).toBe(51);
});

/** Two people, each seen at moments of their own, for so many seconds. How many seconds apart what is drawn of them is, at the end. */
function pair(a: Fix[], b: Fix[], until: number, shared = true) {
  const due = [[...a], [...b]], plays = due.map((d) => start(d[0]!, d.shift()!.at + 3 * S));
  for (let now = 23 * S; now <= until * S; now += FRAME) due.forEach((d, k) => {
    while (d[0] && d[0].at + 3 * S <= now) plays[k] = take(plays[k]!, d.shift()!, now);
    plays[k] = step(plays[k]!, now, shared ? amid(plays[k]!, plays, 54 * S) : 54 * S);
  });
  return Math.abs(plays[0]!.head - plays[1]!.head) / S;
}

test("those who travel together are shown at one moment, though one of them was waited for longer, and others are not held up", () => {
  const seen = (moments: number[], beside = 0) => moments.map((s) => fix(s, s * 10, beside));
  const [one, other] = [[0, 45, 90, 175, 220, 265, 310], [20, 65, 110, 155, 200, 245, 290]];
  expect(pair(seen(one!), seen(other!), 270, false)).toBeGreaterThan(10);
  expect(pair(seen(one!), seen(other!), 270)).toBeLessThan(5);
  expect(pair(seen(one!), seen(other!, 2000), 270)).toBeGreaterThan(10);
});
