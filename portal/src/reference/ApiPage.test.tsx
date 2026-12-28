import { QueryClientProvider } from "@tanstack/react-query";
import { act } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import contract from "../../contract/v1.json";
import { newCache } from "../api/cache";
import { setTheme } from "../shell/theme";
import { onceDone } from "../testWait";
import ApiPage from "./ApiPage";
import { canTry, type Described } from "./reader";

let box: HTMLElement, root: Root;
beforeEach(() => {
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  document.body.append((box = document.createElement("div")));
  root = createRoot(box);
});
afterEach(async () => {
  await act(async () => root.unmount());
  box.remove();
  setTheme("auto");
  vi.unstubAllGlobals();
});
/** Drawing the whole document takes a busy machine longer than what is waited by itself. */
const soon = (done: () => void) => vi.waitFor(() => onceDone(done), { timeout: 8_000 });
const open = () => act(async () => root.render(<QueryClientProvider client={newCache()}><ApiPage /></QueryClientProvider>));
const press = async (what: string) => { await soon(() => expect(box.querySelector(what)).not.toBeNull()); await act(async () => box.querySelector<HTMLElement>(what)!.click()); };

test("what only reads can be tried, and nothing that changes something, signs in or never ends", () => {
  const all = Object.entries((contract as Described).paths).flatMap(([path, ways]) => Object.entries(ways).map(([way, { "x-nora-kind": kind }]) => ({ path, way, kind })));
  const kinds = (tried: boolean) => [...new Set(all.filter(({ path, way }) => canTry(contract as Described, path, way) === tried).map(({ kind }) => kind ?? "contract"))].sort();
  expect(kinds(true)).toEqual(["blob", "item", "list", "operation_record", "query", "sub_item", "sub_list"]);
  expect(kinds(false)).toEqual(["call", "changes", "contract", "operation", "report", "sign_in_step", "upload"]);
});

test("a read is tried on the page and answered by Nora, and a change is only described", async () => {
  await open();
  await press("#operations-tag-graph .expand-operation");
  await press("#operations-graph-list_drafts .opblock-summary-control");
  await press("#operations-graph-list_drafts .try-out__btn");
  await press("#operations-graph-list_drafts .execute");
  await soon(() => expect(box.querySelector("#operations-graph-list_drafts .live-responses-table")?.textContent).toContain('"source": "sample"'));
  await press("#operations-tag-files .expand-operation");
  await press("#operations-files-submit_document_operations .opblock-summary-control");
  await soon(() => expect(box.querySelector("#operations-files-submit_document_operations .opblock-body")?.textContent).toContain("Request body"));
  expect(box.querySelector("#operations-files-submit_document_operations .try-out__btn")).toBeNull();
  // The session goes along by itself, and a second way in beside it would be refused.
  expect(box.querySelectorAll(".authorization__btn, .authorize")).toHaveLength(0);
  // The reader puts its operations in a section, never a nested main, and titles internal group names.
  expect([box.querySelectorAll("main").length, !!box.querySelector("section#operations")]).toEqual([0, true]);
  expect([box.querySelectorAll("h1").length, box.querySelector("h2.title") !== null, box.querySelector("select#servers")?.getAttribute("aria-label")]).toEqual([1, true, "Server"]);
  const tags = [...box.querySelectorAll(".opblock-tag a span")].map((el) => el.textContent);
  expect(tags).toEqual(expect.arrayContaining(["Graph", "Actions and messages", "Contract and live updates"]));
  expect(tags.some((name) => name === "door" || name === "intake")).toBe(false);
}, 60_000);

test("the reader is dark when the page is, and leaves nothing of it behind", async () => {
  const dark = () => document.documentElement.classList.contains("dark-mode");
  await open();
  expect(dark()).toBe(false);
  await act(async () => setTheme("dark"));
  expect(dark()).toBe(true);
  await act(async () => root.render(null));
  expect(dark()).toBe(false);
});
