import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import { CirclePage, type CircleSearch } from "./CirclePage";
import { change, instant, pickPlace, useToday, view } from "./moment";
import { zone } from "../zone";

const navigate = vi.fn();
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => navigate }));
vi.mock("../now", () => ({ nowMs: () => Date.now(), now: () => new Date(), pace: () => 1 }));
vi.mock("./CityMap", () => ({ CityMap: () => null }));
vi.mock("./TimeBar", () => ({ TimeBar: () => null }));
vi.mock("./Panel", () => ({ Panel: () => null }));

let root: Root;
async function open(search: CircleSearch) {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  root = createRoot(document.createElement("div"));
  await act(async () => root.render(<CirclePage search={search} />));
  await act(async () => void vi.advanceTimersByTime(1_000));
}
beforeEach(() => { vi.useFakeTimers(); navigate.mockClear(); });
afterEach(() => act(async () => root.unmount()));

test("what the address does not hold moves nobody to it, for going there again would fade the whole map", async () => {
  await open({});
  change({ hidden: ["events"] });
  vi.advanceTimersByTime(1_000);
  change({ hidden: [] });
  vi.advanceTimersByTime(1_000);
  expect(navigate).not.toHaveBeenCalled();
});

test("what it does hold is written to it once", async () => {
  await open({});
  pickPlace("place-a");
  vi.advanceTimersByTime(1_000);
  expect(navigate).toHaveBeenCalledExactlyOnceWith(expect.objectContaining({ search: { place: "place-a" }, replace: true, viewTransition: false }));
});

test("when the days turn out to be those of another zone the moment looked at stays, and is found on its day at once", async () => {
  const home = zone.get(), at = "2026-10-24T18:00Z", Today = () => <>{useToday()}</>, box = document.createElement("div");
  onTestFinished(() => zone.set(home));
  vi.setSystemTime(Date.parse("2026-10-25T12:00:00Z"));
  zone.set("UTC");
  await open({ at });
  const today = createRoot(box);
  await act(async () => today.render(<Today />));
  const seen = () => [view.get().day, new Date(instant()).toISOString().slice(0, 16) + "Z", box.textContent];
  expect(seen()).toEqual([-1, at, "2026-10-25"]);
  // It is the same day in both, but what was in the evening of one is in the night of the other.
  await act(async () => zone.set("Asia/Hong_Kong"));
  expect(seen()).toEqual([0, at, "2026-10-25"]);
  await act(async () => zone.set("Pacific/Kiritimati"));
  expect(seen()).toEqual([-1, at, "2026-10-26"]);
  await act(async () => today.unmount());
});
