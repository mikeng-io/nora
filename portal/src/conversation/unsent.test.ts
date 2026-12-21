import { beforeEach, describe, expect, it } from "vitest";
import { discard, holdsText, say, unsent, writtenBy } from "./unsent";

const device = () => Object.values({ ...localStorage }).join();

beforeEach(() => {
  writtenBy(null);
  localStorage.clear();
});

describe("what is written and not sent", () => {
  it("comes back for the person who wrote it, and for nobody else", () => {
    writtenBy("a");
    unsent.set({ ...unsent.get(), draft: "see you at" });
    say("I'm late", null);
    writtenBy("b");
    expect(holdsText(unsent.get())).toBe(false);
    writtenBy("a");
    expect(unsent.get().draft).toBe("see you at");
    expect(unsent.get().waiting.map((w) => w.text)).toEqual(["I'm late"]);
  });

  it("is gone from the device once discarded", () => {
    writtenBy("a");
    say("never mind", null);
    discard("a");
    expect(device()).toBe("");
    writtenBy("a");
    expect(holdsText(unsent.get())).toBe(false);
  });

  it("is discarded even when the page already knows the session is over", () => {
    writtenBy("a");
    say("never mind", null);
    writtenBy(null);
    discard("a");
    expect(device()).toBe("");
  });

  it("keeps the record it was about, never that record's words", () => {
    writtenBy("a");
    say("why?", { kind: "row", id: "claim-1", label: "You prefer mornings." });
    expect(device()).toContain("claim-1");
    expect(device()).not.toContain("mornings");
  });

  it("gives what was typed before the page knew who is here to that person", () => {
    unsent.set({ draft: "hello", waiting: [] });
    expect(device()).toBe("");
    writtenBy("a");
    expect(unsent.get().draft).toBe("hello");
    expect(device()).toContain("hello");
  });
});
