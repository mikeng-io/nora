import { expect, test } from "vitest";
import { moodOf } from "./mood";

test("what cannot be read is never shown as Nora at work or awake", () => {
  expect(moodOf(undefined, true, "spoke")).toBe("away");
  expect(moodOf("unavailable", true, "typed")).toBe("away");
});
test("she works before she listens, and her answer comes before both", () => {
  expect(moodOf("awake", false, "typed")).toBe("listening");
  expect(moodOf("awake", true, "typed")).toBe("thinking");
  expect(moodOf("awake", true, "spoke")).toBe("speaking");
  expect(moodOf("resting", false, null)).toBe("resting");
});
