import { beforeEach, describe, expect, it, vi } from "vitest";

type Unsent = typeof import("./unsent");
/** One open page: the same device, its own memory. */
async function page(): Promise<Unsent> {
  vi.resetModules();
  return import("./unsent");
}
const device = () => Object.values({ ...localStorage }).join();
const texts = (p: Unsent) => p.unsent.get().waiting.map((w) => w.text);
/** What a browser tells the other pages when one of them changes what is kept. */
const told = () => dispatchEvent(new StorageEvent("storage", { key: null }));

beforeEach(() => {
  localStorage.clear();
  sessionStorage.clear();
});

describe("what is written and not sent", () => {
  it("comes back for the person who wrote it, and for nobody else", async () => {
    const p = await page();
    p.writtenBy("a");
    p.type("see you at");
    p.say("I'm late", null);
    p.writtenBy("b");
    expect(p.holdsText(p.unsent.get())).toBe(false);
    p.writtenBy("a");
    expect(p.unsent.get().draft).toBe("see you at");
    expect(texts(p)).toEqual(["I'm late"]);
  });

  it("is gone from the device once discarded, whether or not the page knows the session is over", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("never mind", null);
    p.ownStorage.setItem("ticks", "[1]");
    p.writtenBy(null);
    p.discard("a");
    expect(device()).toBe("");
    p.writtenBy("a");
    expect(p.holdsText(p.unsent.get())).toBe(false);
  });

  it("keeps the record and the line it was about, never their words", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("why?", { kind: "row", id: "claim-1", label: "You prefer mornings." }, { line: "l7", text: "She told me so" });
    expect(device()).toContain("claim-1");
    expect(device()).toContain("l7");
    expect(device()).not.toMatch(/mornings|told me/);
  });

  it("stays when she would not take it, with whatever was being typed", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("first", null);
    p.type("half a thought");
    p.refuse(p.unsent.get().waiting[0]!.id);
    expect(p.unsent.get()).toMatchObject({ draft: "half a thought", waiting: [{ text: "first", refused: true }] });
    const reopened = await page();
    reopened.writtenBy("a");
    expect(reopened.unsent.get()).toMatchObject({ draft: "half a thought", waiting: [{ text: "first", refused: true }] });
  });

  it("is not lost or sent again because a second page is open", async () => {
    const one = await page();
    one.writtenBy("a");
    const two = await page();
    two.writtenBy("a");
    one.say("written in one", null);
    two.type("typed in two");
    told();
    expect(texts(two)).toEqual(["written in one"]);
    expect(one.unsent.get().draft).toBe("typed in two");
    two.took(two.unsent.get().waiting[0]!.id);
    told();
    expect(texts(one)).toEqual([]);
  });

  it("outlives a reload while it is not known who is here, and is then theirs", async () => {
    const p = await page();
    p.say("hello", null);
    expect(device()).toBe("");
    const reloaded = await page();
    expect(texts(reloaded)).toEqual(["hello"]);
    reloaded.writtenBy("a");
    expect(device()).toContain("hello");
    expect(sessionStorage.length).toBe(0);
  });

  it("goes when nobody was known and the session ends", async () => {
    const p = await page();
    p.say("hello", null);
    p.writtenBy(null);
    p.writtenBy("b");
    expect(texts(p)).toEqual([]);
    expect(sessionStorage.length).toBe(0);
  });
});
