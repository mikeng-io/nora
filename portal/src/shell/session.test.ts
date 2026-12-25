import { beforeEach, expect, test, vi } from "vitest";
import type { Me } from "../api/proposed";

const LAST = "nora/last";
/** One open page: the same device, its own memory. */
async function page() {
  vi.resetModules();
  const [session, words, circle, query] = [await import("./session"), await import("../conversation/unsent"), await import("../circle/moment"), await import("@tanstack/react-query")];
  // As the frame does: without somebody listening the page looks at neither the way out nor its own return.
  query.onlineManager.subscribe(() => {});
  query.focusManager.subscribe(() => {});
  return { ...session, ...circle, now: session.session.get, writer: () => words.unsent.get().who, reads: () => query.onlineManager.isOnline() };
}
const me = (id: string): Me => ({ person: { id, name: id }, operator: false });
/** Another page of the device says who is here, or that nobody is. */
const elsewhere = (person: string | null, told = true) => {
  if (person === null) localStorage.removeItem(LAST);
  else localStorage.setItem(LAST, person);
  if (told) dispatchEvent(new StorageEvent("storage", { key: LAST, newValue: person }));
};

beforeEach(() => localStorage.clear());

test("while Nora cannot be asked it is whoever was here last, and nothing is read or sent for them", async () => {
  (await page()).present(me("a"));
  const p = await page();
  expect(p.now().person).toBeNull();
  p.recall();
  expect(p.now()).toMatchObject({ person: "a", me: null, sure: false });
  expect(p.writer()).toBe("a");
  expect(p.reads()).toBe(false);
});

test("after signing out it is nobody, until Nora says who", async () => {
  const p = await page();
  p.present(me("a"));
  p.signedOut();
  p.recall();
  expect(p.now()).toMatchObject({ person: null, asking: 1 });
  expect(localStorage.getItem(LAST)).toBeNull();
  p.present(me("b"));
  expect(p.now()).toMatchObject({ person: "b", sure: true });
});

test("signing out lets go of the pieces of the map that show where they looked, and not of the app", async () => {
  const gone: string[] = [];
  vi.stubGlobal("caches", { keys: async () => ["app-1", "notice", "map-a"], delete: async (name: string) => gone.push(name) });
  (await page()).signedOut();
  await vi.waitFor(() => expect(gone).toEqual(["map-a"]));
  vi.unstubAllGlobals();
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

test("what one person did not get done is not told to whoever comes next, by whichever way they left", async () => {
  const p = await page(), { undone } = await import("../gate/returned"), stop = p.onOthers();
  for (const leave of [() => p.signedOut(), () => elsewhere("b")]) {
    p.present(me("a"));
    undone.set(true);
    p.doubt();
    p.present(me("a"));
    expect(undone.get()).toBe(true);
    leave();
    expect(undone.get()).toBe(false);
  }
  stop();
});

test("in doubt the same person stays, and nothing is read or sent until she has said it again", async () => {
  const p = await page();
  p.present(me("a"));
  expect(p.reads()).toBe(true);
  p.doubt();
  expect(p.now()).toMatchObject({ person: "a", sure: false });
  expect(p.reads()).toBe(false);
  p.present(me("a"));
  expect(p.now().sure).toBe(true);
  expect(p.reads()).toBe(true);
});

test("a change of person on another page of the device is noticed here, whether somebody is here or still being asked for", async () => {
  const p = await page();
  const stop = p.onOthers();
  p.present(me("a"));
  dispatchEvent(new StorageEvent("storage", { key: "nora/a/draft", newValue: "x" }));
  expect(p.now().person).toBe("a");
  elsewhere(null);
  expect(p.now()).toMatchObject({ person: null, asking: 1 });
  elsewhere("b");
  expect(p.now()).toMatchObject({ person: null, asking: 2 });
  stop();
});

test("an answer that was asked for before somebody else came is not believed", async () => {
  elsewhere("a");
  const p = await page();
  elsewhere("b", false);
  p.present(me("a"));
  expect(p.now()).toMatchObject({ person: null, sure: false, asking: 1 });
  expect(localStorage.getItem(LAST)).toBe("b");
});

test("someone who signs in where nobody was kept is noticed by a page that is still asking", async () => {
  (await page()).present(me("a"));
  const [open, signIn] = [await page(), await page()];
  // The sign-in page opens, and the other page asks again who is here: it is still the last person.
  signIn.signedOut();
  expect(localStorage.getItem(LAST)).toBeNull();
  open.askAgain();
  // Somebody else signs in before that is answered.
  signIn.signedOut();
  open.present(me("a"));
  expect(open.now()).toMatchObject({ person: null, sure: false });
  expect(localStorage.getItem(LAST)).toBeNull();
});

test("coming back to the page puts it in doubt, and shows nobody when someone else was here meanwhile", async () => {
  const p = await page();
  p.present(me("a"));
  dispatchEvent(new Event("visibilitychange"));
  expect(p.now()).toMatchObject({ person: "a", sure: false });
  p.present(me("a"));
  elsewhere("b", false);
  dispatchEvent(new Event("visibilitychange"));
  expect(p.now().person).toBeNull();
});

test("what a person asks for waits for certainty, and is not done for somebody else", async () => {
  const p = await page();
  p.present(me("a"));
  await expect(p.certain()).resolves.toBe(true);
  p.doubt();
  const same = p.certain();
  p.present(me("a"));
  await expect(same).resolves.toBe(true);
  p.doubt();
  const other = p.certain();
  p.present(me("b"));
  await expect(other).resolves.toBe(false);
  p.doubt();
  await expect(p.certain(1)).resolves.toBe(false);
});

test("a device that keeps nothing still knows who is here while the page is open", async () => {
  const refused = vi.spyOn(Storage.prototype, "getItem").mockImplementation(() => { throw new Error("refused"); });
  const p = await page();
  p.present(me("a"));
  dispatchEvent(new Event("visibilitychange"));
  expect(p.now()).toMatchObject({ person: "a", sure: false });
  refused.mockRestore();
});
