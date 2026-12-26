import { describe, expect, it } from "vitest";
import { checklistKey, hashText, readTicks } from "./checklist-state";

const holding = (value: string) => ({ getItem: () => value });

describe("hashText", () => {
  it("is stable and short", () => {
    expect(hashText("abc")).toBe(hashText("abc"));
    expect(hashText("abc")).not.toBe(hashText("abd"));
    expect(hashText("")).toMatch(/^[0-9a-z]+$/);
  });
});

describe("checklistKey", () => {
  it("names the document, or none for a fixture", () => {
    expect(checklistKey("d1", undefined, ["a"])).toMatch(/^nora:check:d1:[0-9a-z]+$/);
    expect(checklistKey(null, undefined, ["a"])).toMatch(/^nora:check::[0-9a-z]+$/);
  });
  it("changes with the items, so a revision starts clean", () => {
    expect(checklistKey("d", undefined, ["a", "b"])).not.toBe(checklistKey("d", undefined, ["a", "c"]));
  });
  it("does not collide on equal text under different titles", () => {
    expect(checklistKey("d", "Before", ["a"])).not.toBe(checklistKey("d", "After", ["a"]));
  });
  it("does not blur item boundaries", () => {
    expect(checklistKey("d", undefined, ["ab", "c"])).not.toBe(checklistKey("d", undefined, ["a", "bc"]));
  });
});

describe("readTicks", () => {
  it("drops garbage and out-of-range entries, sorted and without doubles", () => {
    expect(readTicks(holding(JSON.stringify([2, 0, 0, 1.5, -1, 9, "x", null])), "k", 3)).toEqual([0, 2]);
    expect(readTicks(holding("{not json"), "k", 3)).toEqual([]);
    expect(readTicks(holding('{"a":1}'), "k", 3)).toEqual([]);
  });
  it("survives a storage that throws, or none at all", () => {
    expect(readTicks({ getItem: () => { throw new Error("blocked"); } }, "k", 3)).toEqual([]);
    expect(readTicks(null, "k", 3)).toEqual([]);
  });
});
