import { act, lazy } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { Late } from "./Late";

test("where the code of a part does not come the rest of the page stays, and says so or leaves it out", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.spyOn(console, "error").mockImplementation(() => {});
  const box = document.createElement("div"), root = createRoot(box);
  let fails = () => {};
  const Part = lazy(() => new Promise<never>((_, no) => { fails = () => no(new TypeError("gone")); }));
  await act(async () => root.render(<><h1>Circle</h1><Late meanwhile="comes"><Part /></Late><Late without={() => null}><Part /></Late></>));
  expect(box.textContent).toBe("Circlecomes");
  await act(async () => fails());
  expect([box.querySelector("h1")?.textContent, box.querySelectorAll("[role=alert]").length]).toEqual(["Circle", 1]);
  await act(async () => root.unmount());
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});
