import { onlineManager } from "@tanstack/react-query";
import { beforeEach, expect, test, vi } from "vitest";
import type { Me } from "../api/proposed";

/** One open page: the same device, its own memory. */
async function page() {
  vi.resetModules();
  const [session, words, circle] = [await import("./session"), await import("../conversation/unsent"), await import("../circle/moment")];
  return { ...session, ...circle, now: session.session.get, writer: () => words.unsent.get().who };
}
const me = (id: string): Me => ({ person: { id, name: id }, may_manage: false, operator: false });
const told = (newValue: string | null, key: string | null = "nora/last") => dispatchEvent(new StorageEvent("storage", { key, newValue }));

beforeEach(() => localStorage.clear());

test("while Nora cannot be asked it is whoever was here last, and nothing may be read or sent for them", async () => {
  (await page()).present(me("a"));
  const p = await page();
  expect(p.now().person).toBeNull();
  p.recall();
  expect(p.now()).toMatchObject({ person: "a", me: null, sure: false });
  expect(p.writer()).toBe("a");
});

test("after signing out it is nobody, until Nora says who", async () => {
  const p = await page();
  p.present(me("a"));
  p.signedOut();
  p.recall();
  expect(p.now()).toMatchObject({ person: null, asking: 1 });
  p.present(me("b"));
  expect(p.now()).toMatchObject({ person: "b", sure: true });
});

test("when it turns out to be somebody else, what the last person chose and wrote is gone", async () => {
  (await page()).present(me("a"));
  const p = await page();
  p.recall();
  p.change({ who: "x" });
  p.present(me("b"));
  expect(p.view.get().who).toBeNull();
  expect(p.writer()).toBe("b");
});

test("in doubt the same person stays, and nothing is sent until she has said it again", async () => {
  const p = await page();
  p.present(me("a"));
  p.doubt();
  expect(p.now()).toMatchObject({ person: "a", sure: false });
  p.present(me("a"));
  expect(p.now().sure).toBe(true);
});

test("a change of person on another page of the device is noticed here", async () => {
  const p = await page();
  p.present(me("a"));
  const changed = vi.fn();
  const stop = p.onOthers(changed);
  told("a");
  told("x", "nora/a/draft");
  expect(changed).not.toHaveBeenCalled();
  told(null);
  told("b");
  told(null, null);
  expect(changed).toHaveBeenCalledTimes(3);
  stop();
});

test("no read leaves before Nora has said who asks", async () => {
  vi.resetModules();
  const { onlineManager: reads } = await import("@tanstack/react-query") as { onlineManager: typeof onlineManager };
  const s = await import("./session");
  expect(reads.isOnline()).toBe(false);
  localStorage.setItem("nora/last", "a");
  s.recall();
  expect(reads.isOnline()).toBe(false);
  s.present(me("a"));
  expect(reads.isOnline()).toBe(true);
  s.askAgain();
  expect(reads.isOnline()).toBe(false);
});
