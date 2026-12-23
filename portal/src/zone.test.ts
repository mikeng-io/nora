import { expect, test, vi } from "vitest";
import { setZone, zone } from "./zone";

test("the next visit starts with the zone that Nora named, and one the browser does not know is not kept", async () => {
  const again = async () => { vi.resetModules(); return (await import("./zone")).zone.get(); };
  setZone("Pacific/Kiritimati");
  setZone("Nowhere/Known");
  expect([zone.get(), await again()]).toEqual(["Pacific/Kiritimati", "Pacific/Kiritimati"]);
  localStorage.setItem("nora.zone", "Nowhere/Known");
  expect(await again()).toBe(new Intl.DateTimeFormat().resolvedOptions().timeZone);
});
