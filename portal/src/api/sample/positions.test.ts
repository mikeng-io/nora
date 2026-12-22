import { expect, test } from "vitest";
import { positions } from "./merged";

test("everyone in the sample who shares has a position, and nobody else has", () => {
  const { outcome, payload } = positions();
  expect(outcome).toBe("ok");
  for (const p of payload!.items) expect(!!p.position?.coordinate.latitude).toBe(p.sharing === "sharing");
});
