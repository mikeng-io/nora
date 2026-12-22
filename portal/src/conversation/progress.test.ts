import { expect, test } from "vitest";
import { owed } from "./progress";

const at = "2026-12-22T10:00:00Z";
test("she is said to have a message until she answers it or it has stood too long, by her clock", () => {
  expect(owed({ from: "person", at }, "2026-12-22T10:00:10Z", 5_000)).toBe(165_000);
  expect(owed({ from: "nora", at }, "2026-12-22T10:00:10Z", 0)).toBe(0);
  expect(owed({ from: "person", at }, "2026-12-22T10:02:00Z", 61_000)).toBe(0);
  expect(owed(undefined, at, 0)).toBe(0);
});
