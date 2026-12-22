import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { graphOf } from "./model";
import { scene } from "./scene";
import { given, matter, NOW, surface } from "./testing";

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(surface);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 1440, 900));
  vi.stubGlobal("getComputedStyle", () => ({ color: "rgb(1, 2, 3)" }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); });

/** A picture at rest, how often it was drawn, and how many frames it still asks for. */
function rested() {
  const drawn = vi.fn();
  const s = scene(document.createElement("div"), document.createElement("canvas"), "/", drawn, () => {})!;
  const g = graphOf(matter(), NOW, "ben");
  s.hold(g);
  vi.advanceTimersByTime(4_000);
  return { s, g, drawn };
}

test("a picture that has come to rest answers when a row is lit, and then rests again", () => {
  const { s, g, drawn } = rested();
  s.seek(-0.2);
  vi.advanceTimersByTime(1_000);
  expect(vi.getTimerCount()).toBe(0);
  drawn.mockClear();
  s.light({ knots: new Map([[g.of("belief")!, 2]]), links: g.of("belief")!.before, veil: 0.2 });
  vi.advanceTimersByTime(3_000);
  expect(drawn).toHaveBeenCalled();
  expect(s.veil).toBeCloseTo(0.2, 1);
  expect(vi.getTimerCount()).toBe(0);
  s.close();
});

test("no time and no while that is not a number gets into the frames, and none of them goes on without end", () => {
  const { s } = rested();
  const eye = s.eye;
  for (const ms of [NaN, Infinity, -1, 0]) {
    s.run(-0.2, 0, ms);
    expect([s.running, s.moment]).toEqual([false, 0]);
    s.look(eye, ms);
    expect(s.flying).toBe(false);
  }
  s.seek(NaN);
  s.look({ ...eye, t: NaN }, 500);
  s.look({ ...eye, day: Infinity });
  vi.advanceTimersByTime(1_000);
  expect([s.moment, s.eye]).toEqual([0, eye]);
  expect(given.get("eye")!.every(Number.isFinite)).toBe(true);
  s.close();
});
