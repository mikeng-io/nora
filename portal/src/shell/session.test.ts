import { QueryClient } from "@tanstack/react-query";
import { beforeEach, expect, test, vi } from "vitest";

/** One open page: the same device, its own memory. */
async function page() {
  vi.resetModules();
  const [session, words, circle] = [await import("./session"), await import("../conversation/unsent"), await import("../circle/moment")];
  const client = new QueryClient();
  return { ...session, ...words, ...circle, client, who: () => words.unsent.get().who };
}
const told = (newValue: string | null) => dispatchEvent(new StorageEvent("storage", { key: "nora/last", newValue }));

beforeEach(() => localStorage.clear());

test("while Nora cannot say who is signed in, it is whoever was here last", async () => {
  (await page()).present("a", new QueryClient());
  const p = await page();
  expect(p.who()).toBeNull();
  p.recall();
  expect(p.who()).toBe("a");
});

test("after signing out it is nobody, until Nora says who", async () => {
  const p = await page();
  p.present("a", p.client);
  p.signedOut(p.client);
  p.recall();
  expect(p.who()).toBeNull();
  p.present("b", p.client);
  expect(p.who()).toBe("b");
});

test("when it turns out to be somebody else, what the last person read and chose is gone", async () => {
  (await page()).present("a", new QueryClient());
  const p = await page();
  p.recall();
  p.client.setQueryData(["claims", "u"], "a's");
  p.change({ who: "x" });
  const before = p.turn.get();
  p.present("b", p.client);
  expect(p.client.getQueryData(["claims", "u"])).toBeUndefined();
  expect(p.view.get().who).toBeNull();
  expect(p.turn.get()).toBe(before + 1);
});

test("a change of person on another page of the device is asked about here too", async () => {
  const p = await page();
  p.present("a", p.client);
  p.client.setQueryData(["me"], "a");
  const stop = p.followOthers(p.client);
  told("a");
  expect(p.who()).toBe("a");
  told(null);
  expect(p.who()).toBeNull();
  expect(p.client.getQueryData(["me"])).toBeUndefined();
  stop();
});
