import { expect, test } from "vitest";
import { owed } from "./progress";

const lines = (...states: (Parameters<typeof owed>[0][number]["answer"])[]) => states.map((answer) => ({ answer }));
test("she is on it while any answer is being worked on, has it while any waits, and else nothing is said", () => {
  expect(owed(lines("answered", "working", "waiting"))).toBe("working");
  expect(owed(lines("ended", "waiting", null))).toBe("taken");
  expect(owed(lines("answered", "ended", "unknown", null))).toBeNull();
  expect(owed([])).toBeNull();
});
