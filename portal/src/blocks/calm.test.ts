import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { whenCalm } from "./calm";

beforeEach(() => { vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "performance"] }); });
afterEach(() => { document.body.replaceChildren(); vi.useRealTimers(); });

test("far parts are drawn one after another once nobody touches the page, and none while somebody does or while one is being drawn", () => {
  const drawn: string[] = [], sheet = document.body.appendChild(Object.assign(document.createElement("div"), { className: "docsheet" }));
  const part = (name: string) => whenCalm(() => { drawn.push(name); sheet.innerHTML = "<i data-drawing></i>"; });
  part("a"); const off = part("b"); part("c");
  for (let i = 0; i < 20; i++) { dispatchEvent(new Event("scroll")); vi.advanceTimersByTime(200); }
  expect(drawn).toEqual([]);
  vi.advanceTimersByTime(3_000);
  expect(drawn).toEqual(["a"]);
  off();
  sheet.replaceChildren();
  vi.advanceTimersByTime(200);
  expect(drawn).toEqual(["a", "c"]);
});

test("one that is never done holds up the others only for a while", () => {
  const drawn: string[] = [];
  document.body.innerHTML = '<div class="docsheet"><i data-drawing></i></div>';
  whenCalm(() => drawn.push("a")); whenCalm(() => drawn.push("b"));
  vi.advanceTimersByTime(20_000);
  expect(drawn).toEqual(["a", "b"]);
});
