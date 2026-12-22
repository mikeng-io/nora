import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { CirclePage, type CircleSearch } from "./CirclePage";
import { change, pickPlace } from "./moment";

const navigate = vi.fn();
vi.mock("@tanstack/react-router", () => ({ useNavigate: () => navigate }));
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
