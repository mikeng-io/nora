import { z } from "zod";
import { afterEach, expect, test, vi } from "vitest";
import { forgetOld } from "./start";

afterEach(() => { localStorage.clear(); vi.unstubAllGlobals(); });

test("what the portal before this one kept is thrown away, and nothing of this one's", async () => {
  const deleteDatabase = vi.fn(), thrown = vi.fn(async () => true);
  vi.stubGlobal("indexedDB", { deleteDatabase });
  vi.stubGlobal("caches", { keys: async () => ["nora-pages-v3", "nora-tiles-t1", "app-1"], delete: thrown });
  for (const key of ["nora-theme", "nora:check:doc-1:abc", "nora.theme", "nora/person-you/draft", "nora/person-you/nora:check:doc-1:abc"]) localStorage.setItem(key, "x");
  forgetOld();
  await vi.waitFor(() => expect(thrown.mock.calls).toEqual([["nora-pages-v3"]]));
  expect([deleteDatabase.mock.calls, Object.keys(localStorage).sort()]).toEqual([[["keyval-store"]], ["nora.theme", "nora/person-you/draft", "nora/person-you/nora:check:doc-1:abc"]]);
});

test("a device that refuses storage opens the app all the same", () => {
  vi.stubGlobal("indexedDB", { deleteDatabase: () => { throw new Error("refused"); } });
  expect(forgetOld).not.toThrow();
});

test("a schema is read without making code from text, which the content policy forbids", () => {
  const made = vi.fn();
  vi.stubGlobal("Function", class { constructor(...of: string[]) { made(of); return () => ({}); } });
  expect(z.object({ a: z.string() }).parse({ a: "b" })).toEqual({ a: "b" });
  expect(made).not.toHaveBeenCalled();
});
