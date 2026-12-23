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

  it("keeps which record it was about and where in her line the picked words stand, never what either says", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("why?", { kind: "row", id: "claim-1", label: "You prefer mornings." }, { line: "l7", part: [4, 11] });
    expect(device()).toContain("claim-1");
    expect(device()).toContain('{"line":"l7","part":[4,11]}');
    expect(device()).not.toMatch(/mornings/);
  });

  it("stays when she would not take it, with whatever was being typed", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("first", null);
    p.type("half a thought");
    p.refuse(p.unsent.get().waiting[0]!.id, "rejected");
    expect(p.unsent.get()).toMatchObject({ draft: "half a thought", waiting: [{ text: "first", refused: "rejected" }] });
    const reopened = await page();
    reopened.writtenBy("a");
    expect(reopened.unsent.get()).toMatchObject({ draft: "half a thought", waiting: [{ text: "first", refused: "rejected" }] });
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

  it("is sent in the order it was written, whichever page it was written in and whatever the clock does", async () => {
    vi.useFakeTimers({ now: 5_000 });
    const one = await page();
    one.writtenBy("a");
    const two = await page();
    two.writtenBy("a");
    one.say("first", null);
    vi.setSystemTime(5_010);
    two.say("second", null);
    vi.setSystemTime(1_000);
    one.say("third", null);
    vi.useRealTimers();
    const order = [];
    for (let next = two.oldest("a"); next; next = two.oldest("a")) { order.push(next.text); two.took(next.id); }
    expect(order).toEqual(["first", "second", "third"]);
    expect(two.oldest("b")).toBeUndefined();
  });

  it("is not sent again once refused, also by a page that had not heard of it yet", async () => {
    const one = await page();
    one.writtenBy("a");
    const two = await page();
    two.writtenBy("a");
    one.say("no", null);
    two.refuse(two.oldest("a")!.id, "rejected");
    expect([two.oldest("a"), one.oldest("a")]).toEqual([undefined, undefined]);
    expect(one.unsent.get().waiting).toMatchObject([{ text: "no", refused: "rejected" }]);
  });

  it("cannot be written while it is not known who writes", async () => {
    const p = await page();
    p.type("hello");
    p.say("hello", null);
    p.ownStorage.setItem("ticks", "[1]");
    expect(p.unsent.get()).toEqual({ who: null, draft: "", about: null, answers: null, files: [], waiting: [] });
    expect(device()).toBe("");
  });

  it("is not touched by an answer to what somebody else sent", async () => {
    const p = await page();
    p.writtenBy("a");
    p.say("from a", null);
    const { id } = p.unsent.get().waiting[0]!;
    p.writtenBy("b");
    p.say("from b", null);
    p.refuse(id, "rejected");
    p.took(id);
    expect(p.unsent.get().waiting).toMatchObject([{ text: "from b" }]);
    expect(p.unsent.get().waiting[0]).not.toHaveProperty("refused");
    p.writtenBy("a");
    expect(texts(p)).toEqual(["from a"]);
  });
});

describe("what the words being typed are about", () => {
  const about = { kind: "thread" as const, id: "t1", label: "Dinner on Friday" }, answers = { line: "l7", part: [4, 11] as [number, number] };
  it("comes back with the words after a reload, without its name, and goes with them", async () => {
    const p = await page();
    p.writtenBy("a");
    p.point({ about });
    p.type("make it nine people", answers);
    expect(device()).not.toContain("Dinner");
    const reopened = await page();
    reopened.writtenBy("a");
    expect(reopened.unsent.get()).toMatchObject({ draft: "make it nine people", about: { ...about, label: "" }, answers });
    reopened.type("", null);
    reopened.point({ about: null });
    expect(device()).toBe("");
  });

  it("does not come back without words, and is nobody else's", async () => {
    const p = await page();
    p.writtenBy("a");
    p.point({ about });
    const reopened = await page();
    reopened.writtenBy("a");
    expect(reopened.unsent.get().about).toBeNull();
    p.type("why?");
    p.writtenBy("b");
    expect(p.unsent.get()).toMatchObject({ draft: "", about: null, answers: null });
  });

  it("stays in the page where it was chosen while another page keeps something else, name and all", async () => {
    const p = await page();
    p.writtenBy("a");
    p.point({ about });
    dispatchEvent(new StorageEvent("storage", { key: "nora/a/seen", newValue: "l9" }));
    expect(p.unsent.get().about).toEqual(about);
    p.type("why?");
    dispatchEvent(new StorageEvent("storage", { key: "nora/a/draft", newValue: "why?" }));
    expect(p.unsent.get().about).toEqual(about);
  });
});

describe("the files beside the words", () => {
  const file = (key: string) => ({ key, name: `${key}.pdf`, type: "application/pdf", size: 1, voice: false });
  it("come back in the order they were chosen, whatever the clock does, and go when they are discarded", async () => {
    vi.useFakeTimers({ now: 5_000 });
    const p = await page();
    p.writtenBy("a");
    p.choose([file("b"), file("a")]);
    vi.setSystemTime(1_000);
    p.choose([file("c")]);
    p.markFile("a", { held: 6_000 });
    vi.useRealTimers();
    const reopened = await page();
    reopened.writtenBy("a");
    expect(reopened.unsent.get().files.map((f) => [f.key, !!f.held])).toEqual([["b", false], ["a", true], ["c", false]]);
    // Signing out asks first, since they would be lost.
    expect(reopened.holdsText(reopened.unsent.get())).toBe(true);
    reopened.discard("a");
    expect(device()).toBe("");
  });

  it("are the same in every open page, and one that Nora has not got is told as not there by a page without its bytes", async () => {
    const one = await page();
    one.writtenBy("a");
    const two = await page(), { standing } = await import("./files");
    two.writtenBy("a");
    one.choose([file("a"), file("b")]);
    told();
    expect(two.unsent.get().files.map(standing)).toEqual(["elsewhere", "elsewhere"]);
    one.markFile("a", { held: Date.now() });
    two.takeOff("b");
    told();
    expect([one, two].map((p) => p.unsent.get().files.map(standing))).toEqual([["held"], ["held"]]);
    one.markFile("a", { held: Date.now() - 24 * 3_600_000 });
    expect(one.unsent.get().files.map(standing)).toEqual(["old"]);
  });
});
