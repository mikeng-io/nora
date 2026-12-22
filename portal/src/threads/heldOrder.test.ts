import { describe, expect, it } from "vitest";
import { holdOrder } from "./heldOrder";

describe("holdOrder", () => {
  it("shows the first answer as it came", () => {
    expect(holdOrder(null, ["a", "b"])).toEqual({ shown: ["a", "b"], waiting: false });
  });

  it("drops what may no longer be seen at once, without waiting", () => {
    expect(holdOrder(["a", "b", "c"], ["a", "c"])).toEqual({ shown: ["a", "c"], waiting: false });
  });

  it("keeps the shown order and waits when the order changes", () => {
    expect(holdOrder(["a", "b"], ["b", "a"])).toEqual({ shown: ["a", "b"], waiting: true });
  });

  it("waits to show a new item", () => {
    expect(holdOrder(["a"], ["n", "a"])).toEqual({ shown: ["a"], waiting: true });
  });
});
