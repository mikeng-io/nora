import { expect, test } from "vitest";
import { moodOf } from "./mood";

test("what cannot be told, or is down, is never shown as Nora awake or listening", () => {
  for (const state of [null, "unknown", "unavailable", "silent"] as const) expect([moodOf(state, null, null), moodOf(state, null, "typed"), moodOf(state, "taken", null)]).toEqual(["away", "away", "away"]);
});
test("until somebody has had an answer since she started she is there and listens", () => {
  expect([moodOf("fresh", null, null), moodOf("fresh", null, "typed"), moodOf("fresh", "taken", null)]).toEqual(["awake", "listening", "thinking"]);
});
test("she works before she listens, and her answer comes before both", () => {
  expect(moodOf("awake", null, "typed")).toBe("listening");
  expect(moodOf("awake", "taken", "typed")).toBe("thinking");
  expect(moodOf("awake", "working", "spoke")).toBe("speaking");
  expect(moodOf("awake", null, null)).toBe("awake");
});
test("that she is seen to answer or to work counts for more than what was last recorded of her", () => {
  for (const state of ["unknown", "unavailable"] as const) expect([moodOf(state, "working", null), moodOf(state, null, "spoke")]).toEqual(["thinking", "speaking"]);
  // Without any answer from her, that she works is only what was read before.
  expect([moodOf("silent", "working", null), moodOf("silent", null, "spoke")]).toEqual(["away", "speaking"]);
});
