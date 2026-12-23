import { describe, expect, it } from "vitest";
import type { PortalLine } from "../api/messages";
import { addresses, answered, answering, partOf, shown } from "./lines";

const lines = ["l1", "l2", "l3"].map((id): PortalLine => ({ id, from: "person", text: "", at: "2026-12-22T10:00:00Z", files: [], about: null, answers: null, answer: null, step: null, card: null }));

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

it("tells a web address in what was said apart, without what closes the sentence around it", () => {
  const found = (text: string) => addresses(text).filter((p) => p.address).map((p) => p.text);
  const all: [string, string[]][] = [
    ["see https://example.org/a.", ["https://example.org/a"]],
    ["(https://example.org/a_(b)), or HTTP://example.org:81?x=1&y=2!", ["https://example.org/a_(b)", "HTTP://example.org:81?x=1&y=2"]],
    ["[the form](https://example.org/form).", ["https://example.org/form"]],
    ["睇https://example.org/a，聽日再講。https://example.org/b」", ["https://example.org/a", "https://example.org/b"]],
    // Only the web, and only where the site can be read for what it is.
    ["javascript:alert(1) data:text/html,x ftp://example.org mailto:a@example.org example.org https://", []],
    ["https://example.org@example.net/a https://ex\u0430mple.org/a", []],
  ];
  for (const [text, links] of all) {
    expect(found(text)).toEqual(links);
    // Not a letter of it is lost or changed.
    expect(addresses(text).map((p) => p.text).join("")).toBe(text);
  }
});
