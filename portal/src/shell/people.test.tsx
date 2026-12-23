import { act } from "react";
import { createRoot } from "react-dom/client";
import { expect, test, vi } from "vitest";
import { Avatars } from "./people";

test("a row of faces shows four and how many more there are, and is read as one list of every name", async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const box = document.body.appendChild(document.createElement("div")), root = createRoot(box);
  const names = ["Ines", "Theo", "Mei", "Ravi", "Ana", "Bo"];
  await act(async () => root.render(<Avatars people={names.map((name) => ({ id: name, name }))} />));
  const row = box.querySelector(".avs")!;
  expect([row.querySelectorAll(".av svg").length, row.querySelector(".av-rest")!.textContent]).toEqual([4, "+2"]);
  expect([row.getAttribute("role"), row.getAttribute("aria-label")]).toEqual(["img", "Ines, Theo, Mei, Ravi, Ana, and Bo"]);
  await act(async () => root.render(<Avatars people={[]} />));
  expect(box.querySelector(".avs")!.hasAttribute("role")).toBe(false);
  await act(async () => root.unmount());
  box.remove();
  vi.unstubAllGlobals();
});
