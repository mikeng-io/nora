import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { keepPlace, putBack } from "./place";

let tall = 0, grow = () => {};
const went = vi.fn();
beforeEach(() => {
  went.mockClear();
  vi.stubGlobal("scrollTo", went);
  vi.stubGlobal("ResizeObserver", class { constructor(tell: () => void) { grow = tell; } observe() {} disconnect() { grow = () => {}; } });
  vi.spyOn(document.documentElement, "scrollHeight", "get").mockImplementation(() => tall);
});
afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); history.replaceState(null, ""); });

test("where somebody was is in the browser's own step, beside what the router keeps there, and is gone back to once there is that much of the page", () => {
  history.replaceState({ key: "a" }, "");
  keepPlace();
  vi.stubGlobal("scrollY", 1500);
  document.dispatchEvent(new Event("scrollend"));
  expect(history.state).toEqual({ key: "a", place: 1500 });
  putBack();
  tall = 900;
  grow();
  expect(went).not.toHaveBeenCalled();
  tall = 4000;
  grow();
  grow();
  expect(went.mock.calls).toEqual([[0, 1500]]);
});

test("whoever moves by themselves before that is left where they are", () => {
  history.replaceState({ place: 1500 }, "");
  putBack();
  dispatchEvent(new Event("wheel"));
  tall = 4000;
  grow();
  expect(went).not.toHaveBeenCalled();
});
