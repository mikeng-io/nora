import { describe, expect, it } from "vitest";
import type { PortalLine } from "../api/messages";
import { answered, answering, partOf, shown } from "./lines";

const lines = ["l1", "l2", "l3"].map((id): PortalLine => ({ id, from: "person", text: "", at: "2026-12-22T10:00:00Z", files: 0, about: null, answers: null, answer: null, card: null }));

describe("a message that was sent", () => {
  const sent = [{ id: "l3", sent: 1000 }, { id: "x", sent: 1000 }, { id: "y" }];
  it("goes from the waiting lines once a read shows it", () => expect(shown(sent, lines, 1500)).toEqual(["l3"]));
  it("goes when the reads have long moved past it, and one not sent never does", () => expect(shown(sent, [], 60_000)).toEqual(["l3", "x"]));
  it("is known by what the room calls it, which is not what it was sent as", () => expect(shown([{ id: "op", line: "l3", sent: 1000 }, { id: "l4", line: "l9", sent: 1000 }], lines, 1500)).toEqual(["op"]));
});

it("what is picked is kept as where it stands in her line, and reads the same again", () => {
  const hers: PortalLine = { ...lines[0]!, id: "h", from: "nora", text: "Monday at nine.\nNot before." };
  expect(partOf(hers.text, "nine.\nNot")).toEqual([10, 19]);
  expect(answered({ line: "h", part: [10, 19] }, [hers])).toBe("nine.\nNot");
  expect([answering({ line: "h", part: "nine.\nNot" }, [hers]), answering({ line: "h", part: null }, [hers]), answering({ line: "gone", part: "nine" }, [hers])]).toEqual([{ line: "h", part: [10, 19] }, { line: "h", part: null }, { line: "gone", part: null }]);
  expect(partOf("Bring  the (blue)\n\n  form. ", "the (blue)\nform.")).toEqual([7, 26]);
  expect([partOf(hers.text, hers.text), partOf(hers.text, "1 picture"), partOf("a".repeat(5000), "a".repeat(4001))]).toEqual([null, null, null]);
  expect([answered({ line: "h", part: null }, [hers]), answered({ line: "gone", part: null }, [hers]), answered({ line: "gone", part: "nine" }, [hers])]).toEqual([hers.text, "", "nine"]);
});
