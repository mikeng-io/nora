import { describe, expect, it } from "vitest";
import type { PortalLine } from "../api/messages";
import { shown } from "./lines";

const lines = ["l1", "l2", "l3"].map((id): PortalLine => ({ id, from: "person", text: "", at: "2026-12-22T10:00:00Z", files: 0, about: null, quote: null, card: null }));

describe("a message that was sent", () => {
  const sent = [{ id: "l3", sent: 1000 }, { id: "x", sent: 1000 }, { id: "y" }];
  it("goes from the waiting lines once a read shows it", () => expect(shown(sent, lines, 1500)).toEqual(["l3"]));
  it("goes when the reads have long moved past it, and one not sent never does", () => expect(shown(sent, [], 60_000)).toEqual(["l3", "x"]));
  it("is known by what the room calls it, which is not what it was sent as", () => expect(shown([{ id: "op", line: "l3", sent: 1000 }, { id: "l4", line: "l9", sent: 1000 }], lines, 1500)).toEqual(["op"]));
});
