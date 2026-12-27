import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { fakeSound, herSound } from "./fakeSound";
import { herVoice } from "./playback";

beforeEach(() => { vi.useFakeTimers(); });
afterEach(() => { vi.useRealTimers(); });

function voice() {
  const sound = fakeSound(), told: [string, number][] = [], talks: boolean[] = [];
  const her = herVoice(sound.ctx, (line, ms) => told.push([line, ms]), (on) => talks.push(on));
  return { ...sound, her, told, talks };
}

test("her sound is played piece after piece without a gap, and a line that has ended is told of whole", () => {
  const { her, pieces, pass, told, talks } = voice();
  her.line("a", false);
  for (let k = 0; k < 3; k++) her.take(herSound(0.5));
  const [one, two, three] = pieces();
  expect([one![1], two![1]]).toEqual([two![0], three![0]]);
  her.line("a", true);
  pass(0.14 + 1.4);
  expect(told).toEqual([]);
  pass(0.2);
  expect(told).toEqual([["a", 1_500]]);
  vi.advanceTimersByTime(300);
  expect(talks).toEqual([true, false]);
});

test("cut off, a line is told of as far as it came out of the loudspeaker, and what still comes of it is not played", () => {
  const { her, ctx, pieces, pass, told, talks } = voice();
  ctx.outputLatency = 0.1;
  her.line("a", false);
  her.take(herSound(1));
  her.take(herSound(1));
  pass(0.14 + 1.3);
  her.stop();
  expect(told).toEqual([["a", 1_200]]);
  expect([pieces(), talks]).toEqual([[], [true, false]]);
  her.take(herSound(1));
  her.line("a", true);
  her.take(herSound(1));
  vi.advanceTimersByTime(5_000);
  expect([pieces(), told.length]).toEqual([[], 1]);
  her.line("b", false);
  her.take(herSound(1));
  expect(pieces()).toHaveLength(1);
});

test("a line that waited in the queue when she was stopped was heard for nothing", () => {
  const { her, pass, told } = voice();
  her.line("a", true);
  her.take(herSound(1));
  her.line("b", false);
  her.take(herSound(1));
  pass(0.14 + 0.5);
  her.stop();
  expect(told).toEqual([["a", 500], ["b", 0]]);
});

test("a line that nobody ends is told of once its sound has been gone for a while, and again with all of it if more comes", () => {
  const { her, pass, told } = voice();
  her.line("a", false);
  her.take(herSound(1));
  pass(2);
  vi.advanceTimersByTime(1_000);
  expect(told).toEqual([]);
  vi.advanceTimersByTime(600);
  her.take(herSound(0.5));
  pass(1);
  her.line("a", true);
  expect(told).toEqual([["a", 1_000], ["a", 1_500]]);
});

test("a line without any sound is told of as not heard, and a new line ends the one before", () => {
  const { her, pass, told } = voice();
  her.line("a", false);
  her.take(herSound(1));
  pass(2);
  her.line("b", true);
  expect(told).toEqual([["a", 1_000]]);
  vi.advanceTimersByTime(1_600);
  expect(told).toEqual([["a", 1_000], ["b", 0]]);
});

test("sound before any line of hers is not played, for nobody could tell what was heard of it", () => {
  const { her, pieces } = voice();
  her.take(herSound(1));
  expect(pieces()).toEqual([]);
  her.line("a", false);
  her.take(herSound(1));
  expect(pieces()).toHaveLength(1);
});
