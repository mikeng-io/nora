import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { scene } from "./scene";
import { given, graphOf, hours, matter, row, surface, woven } from "./testing";

vi.mock("../now", () => { const at = Date.parse("2026-05-10T12:00:00Z"); return { nowMs: () => at, now: () => new Date(at), pace: () => 1 }; });

beforeEach(() => {
  vi.useFakeTimers();
  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockReturnValue(surface);
  vi.spyOn(HTMLElement.prototype, "getBoundingClientRect").mockReturnValue(new DOMRect(0, 0, 1440, 900));
  vi.stubGlobal("getComputedStyle", () => ({ color: "rgb(1, 2, 3)" }));
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); vi.useRealTimers(); });

/** A picture at rest, how often it was drawn, and how many frames it still asks for. */
async function rested(rows = matter()) {
  const drawn = vi.fn(), reached = vi.fn();
  const s = scene(document.createElement("div"), document.createElement("canvas"), "/", { drawn, reached, gave: () => {} })!;
  const g = await graphOf(rows);
  s.hold(g);
  vi.advanceTimersByTime(4_000);
  return { s, g, drawn, reached };
}

test("a picture that has come to rest answers when a row is lit, and then rests again", async () => {
  const { s, g, drawn } = await rested();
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

test("no time and no while that is not a number gets into the frames, and none of them goes on without end", async () => {
  const { s } = await rested();
  const eye = s.eye;
  for (const ms of [NaN, Infinity, -1, 0]) {
    s.run(-0.2, 0, ms);
    expect([s.running, s.moment]).toEqual([false, 0]);
    s.look(eye, ms);
    expect(s.flying).toBe(false);
  }
  s.seek(NaN);
  s.seek(3);
  s.look({ ...eye, t: NaN }, 500);
  s.look({ ...eye, day: Infinity });
  vi.advanceTimersByTime(1_000);
  expect([s.moment, s.eye]).toEqual([0, eye]);
  expect(given.get("eye")!.every(Number.isFinite)).toBe(true);
  s.close();
});

test("older rows are woven on while the eye and the moment stay where they are, and only a hand asks for them", async () => {
  const { s, g, reached } = await rested([...matter(), row("first", "item", "message", 24 * 80, { by: "ann" })]);
  s.run(-30, 0, 200);
  vi.advanceTimersByTime(1_000);
  expect(reached).not.toHaveBeenCalled();
  s.pull(-30, 1_000);
  expect(reached.mock.lastCall![0]).toBeLessThan(-100);
  vi.advanceTimersByTime(1_000);
  const was = [s.eye, s.moment, s.see(g.of("belief")!.t, 0.3, 1)], from = woven.at(-1)!;
  s.hold({ ...g, first: -120 });
  vi.advanceTimersByTime(300);
  expect(woven.at(-1)).toBeLessThan(from);
  expect(woven.at(-1)).toBeGreaterThan(-121);
  vi.advanceTimersByTime(2_000);
  expect(woven.at(-1)).toBe(-121);
  expect([s.eye, s.moment, s.see(g.of("belief")!.t, 0.3, 1)]).toEqual(was);
  s.close();
});

test("the rows a pointer means are those around it, the nearest first and none that came after the moment shown", async () => {
  const { s, g } = await rested();
  const [x, y] = s.see(g.of("aim")!.t, g.of("aim")!.y, g.of("aim")!.z);
  const near = s.near(x, y, 200).map((o) => o.k.row.id);
  expect(near[0]).toBe("aim");
  expect(near).toContain("belief");
  s.seek(-5.5 / 24);
  expect(s.near(x, y, 200).map((o) => o.k.row.id)).not.toContain("aim");
  s.close();
});

test("coming nearer keeps the row nearest the hand where it is, and stops while a day still fills the page", async () => {
  // Wide enough on both sides that the edge of what is woven does not push it.
  const { s, g } = await rested([...matter(), row("first", "item", "message", 24 * 80, { by: "ann" }), row("far", "intention", "achieve", 1, { state: "open", due_at: hours(24 * 80) })]);
  const aim = g.of("aim")!, across = () => s.see(aim.t, aim.y, aim.z)[0];
  const [x, y] = s.see(aim.t, aim.y, aim.z);
  s.zoom(6, x, 0, y);
  expect(across()).toBeCloseTo(x, 0);
  for (let i = 0; i < 12; i++) s.zoom(2, x, 0, y);
  expect(s.eye.day).toBeLessThanOrEqual(1_000);
  s.close();
});
