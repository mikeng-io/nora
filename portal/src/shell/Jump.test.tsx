import { QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

const went = vi.hoisted(() => vi.fn());
vi.mock("@tanstack/react-router", async (all) => ({ ...(await all<object>()), useNavigate: () => went }));

import { newCache } from "../api/cache";
import { people } from "../api/sample/common";
import { talk } from "../conversation/state";
import { type, unsent } from "../conversation/unsent";
import { Jump, jump } from "./Jump";
import { askAgain, present } from "./session";
import { onceDone } from "../testWait";

let box: HTMLElement, root: Root;
const field = () => box.querySelector<HTMLInputElement>(".jumpin input")!;
const look = (words: string) => act(async () => { Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value")!.set!.call(field(), words); field().dispatchEvent(new Event("input", { bubbles: true })); });
const key = (name: string) => act(async () => void field().dispatchEvent(new KeyboardEvent("keydown", { key: name, bubbles: true, cancelable: true })));
const rows = () => [...box.querySelectorAll(".jn")].map((r) => r.textContent);
const chosen = () => box.querySelector("[aria-selected=true] .jn")?.textContent;

beforeEach(async () => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  vi.stubGlobal("ResizeObserver", class { observe() {} unobserve() {} disconnect() {} });
  Object.assign(HTMLElement.prototype, { scrollIntoView: () => {} });
  Object.assign(HTMLDialogElement.prototype, { showModal(this: HTMLElement) { this.setAttribute("open", ""); }, close() {} });
  localStorage.clear();
  went.mockReset();
  askAgain();
  present({ person: people.you, operator: false });
  document.body.append((box = document.createElement("div")));
  await act(async () => { jump.set(true); (root = createRoot(box)).render(<QueryClientProvider client={newCache()}><Jump /></QueryClientProvider>); });
  await vi.waitFor(() => onceDone(() => expect(box.querySelector(".tacked")).toBeNull()));
});
afterEach(async () => { await act(async () => { root.unmount(); jump.set(false); talk.open.set(false); type(""); }); box.remove(); vi.unstubAllGlobals(); });

test("a name that is not found sends nothing: Enter does nothing by itself, and the row for Nora only puts the words into the message", async () => {
  type("Tell Theo");
  await look("nobody");
  expect([rows(), chosen()]).toEqual([["Ask Nora: nobody"], undefined]);
  await key("Enter");
  expect([jump.get(), talk.open.get(), unsent.get().draft]).toEqual([true, false, "Tell Theo"]);
  await key("ArrowDown");
  expect(chosen()).toBe("Ask Nora: nobody");
  await key("Enter");
  expect([jump.get(), talk.open.get(), unsent.get().draft, unsent.get().waiting]).toEqual([false, true, "Tell Theo\nnobody", []]);
});

test("what is called as it was typed comes first, a page before anything else of that name", async () => {
  await look("mei");
  expect([chosen(), rows().at(-1)]).toEqual(["Mei", "Ask Nora: mei"]);
  await look("music");
  await key("Enter");
  expect(went.mock.calls.map(([to]) => (to as { to: string }).to)).toEqual(["/music"]);
});

test("people stand first, and whoever looks is found once, as the page of their own", async () => {
  expect(rows().slice(0, 4)).toEqual(["Mei", "Ravi", "Theo", "Find a place for Wednesday's dinner"]);
  await look("you");
  expect(rows().filter((name) => name === "You")).toHaveLength(1);
  await key("Enter");
  expect(went.mock.calls.map(([to]) => (to as { to: string }).to)).toEqual(["/you"]);
});

test("what an area of the app brings along stands before all else, also before anything is typed, and is gone with it", async () => {
  const { beside } = await import("./Jump"), go = vi.fn();
  await act(async () => beside.set({ label: "Go to a setting", placeholder: "A setting", items: [{ id: "one", name: "Mei's setting", mark: null, go }] }));
  expect([rows(), field().placeholder, box.querySelector("dialog")!.getAttribute("aria-label")]).toEqual([["Mei's setting"], "A setting", "Go to a setting"]);
  await look("mei's");
  expect(chosen()).toBe("Mei's setting");
  await key("Enter");
  expect([go.mock.calls.length, jump.get()]).toEqual([1, false]);
  await act(async () => { beside.set(null); jump.set(true); });
  expect(rows()).toContain("Mei");
});

test("another agent that runs here is gone to from the box as well, in a tab of its own", async () => {
  const opens = vi.spyOn(window, "open").mockReturnValue(null), { calm } = await import("./calm");
  await act(async () => calm.set(true));
  await look("fern");
  await vi.waitFor(() => onceDone(() => expect(rows()).toContain("Fern")));
  await key("Enter");
  expect([opens.mock.calls, went.mock.calls]).toEqual([[["https://fern.example/", "_blank", "noopener"]], []]);
  opens.mockRestore();
});
