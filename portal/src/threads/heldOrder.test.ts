import { describe, expect, it } from "vitest";
import { holdOrder } from "./heldOrder";

const held = (...ids: string[]) => ({ ids, pages: 1 });

describe("holdOrder", () => {
  it("shows the first answer as it came", () => {
    expect(holdOrder(null, [["a", "b"]])).toEqual({ shown: ["a", "b"], waiting: false });
  });

  it("drops what may no longer be seen at once, without waiting", () => {
    expect(holdOrder(held("a", "b", "c"), [["a", "c"]])).toEqual({ shown: ["a", "c"], waiting: false });
  });

  it("keeps the shown order and waits when the order changes", () => {
    expect(holdOrder(held("a", "b"), [["b", "a"]])).toEqual({ shown: ["a", "b"], waiting: true });
  });

  it("waits to show a new item", () => {
    expect(holdOrder(held("a"), [["n", "a"]])).toEqual({ shown: ["a"], waiting: true });
  });

  it("shows a page that was asked for at the end, while other changes go on waiting", () => {
    expect(holdOrder(held("a", "b"), [["a", "b"], ["b", "c"]])).toEqual({ shown: ["a", "b", "c"], waiting: false });
    expect(holdOrder(held("a", "b"), [["n", "a", "b"], ["c"]])).toEqual({ shown: ["a", "b", "c"], waiting: true });
  });

  it("shows the first thread of an empty list at once", () => {
    expect(holdOrder(held(), [["a"]])).toEqual({ shown: ["a"], waiting: false });
  });

  it("keeps no thread from sight that may have come back under a new id", () => {
    expect(holdOrder(held("a", "b"), [["a", "b2"]])).toEqual({ shown: ["a", "b2"], waiting: false });
  });
});
