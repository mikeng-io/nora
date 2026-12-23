import { act as settled } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test } from "vitest";
import type { Done } from "../api/proposed";
import { useAct } from "./act";
import { session } from "./session";

let root: Root, box: HTMLElement, doing: ReturnType<typeof useAct>;
function Page() {
  doing = useAct({ list_full: "music.full" });
  return doing.failure;
}
beforeEach(async () => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  session.set({ ...session.get(), sure: true, person: "person-you" });
  root = createRoot((box = document.createElement("div")));
  await settled(async () => root.render(<Page />));
});
afterEach(() => settled(async () => root.unmount()));

test("a refusal is said in the page's own sentence for its reason, and any other in the common one", async () => {
  const said = async (done: Done) => { await settled(async () => void (await doing.act(async () => done))); return box.textContent; };
  expect(await said({ outcome: "rejected", reason: "list_full" })).toContain("The list is full");
  expect(await said({ outcome: "rejected", reason: "not_yours" })).toContain("That could not be done");
  expect(await said({ outcome: "incomplete" })).toContain("Only part of this was done");
  expect(await said({ outcome: "unavailable" })).toContain("Nora did not answer");
  expect([await said({ outcome: "denied", reason: "left" }), await said({ outcome: "complete" })]).toEqual(["", ""]);
});
