import { expect, test } from "vitest";
import type { PortalLine } from "../api/messages";
import { doing } from "./progress";

const lines = (...all: [PortalLine["answer"], PortalLine["step"]?][]) => all.map(([answer, step = null], i) => ({ id: `${i}`, answer, step }));
test("the step is that of the answer she is on, whichever others wait, and one that is over has none", () => {
  expect(doing(lines(["answered"], ["working", "looking"], ["waiting"]))).toEqual({ step: "looking", of: "1" });
  expect(doing(lines(["working"], ["waiting"]))).toEqual({ step: "working", of: "0" });
  expect(doing(lines(["ended"], ["waiting"], [null]))).toEqual({ step: "taken", of: "1" });
  expect(doing(lines(["answered", "writing"], ["ended", "reading"], ["unknown", "looking"], [null]))).toBeNull();
  expect(doing([])).toBeNull();
  // Without a model she takes nothing up, and what waits says so; one she is on is still told first.
  const waits = { id: "2", answer: "waiting", step: null, waitsFor: "model" } as const;
  expect(doing([waits])).toEqual({ step: "noModel", of: "2" });
  expect(doing([...lines(["working"]), waits])).toEqual({ step: "working", of: "0" });
  // Where two are said to be worked on, it is the later that she is on.
  expect(doing(lines(["working", "writing"], ["working", "reading"]))).toEqual({ step: "reading", of: "1" });
});
