import { expect, test } from "vitest";
import type { PortalLine } from "../api/messages";
import { doing } from "./progress";

const lines = (...all: [PortalLine["answer"], PortalLine["step"]?][]) => all.map(([answer, step = null]) => ({ answer, step }));
test("the step is that of the answer she is on, whichever others wait, and one that is over has none", () => {
  expect(doing(lines(["answered"], ["working", "looking"], ["waiting"]))).toBe("looking");
  expect(doing(lines(["working"], ["waiting"]))).toBe("working");
  expect(doing(lines(["ended"], ["waiting"], [null]))).toBe("taken");
  expect(doing(lines(["answered", "writing"], ["ended", "reading"], ["unknown", "looking"], [null]))).toBeNull();
  expect(doing([])).toBeNull();
});
