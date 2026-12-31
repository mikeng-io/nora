import { describe, expect, it } from "vitest";
import type { PortalLine } from "../api/messages";
import { addresses, answered, answering, onlyLink, onlyShared, partOf, piecesOf, placeOf, shortly, shown } from "./lines";

const lines = ["l1", "l2", "l3"].map((id): PortalLine => ({ id, from: "person", text: "", at: "2026-12-22T10:00:00Z", files: [], about: null, answers: null, answer: null, step: null, card: null, spoken: null, camera: null }));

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

it("a web address is told by its site and the last of it that reads as words", () => {
  const all: [string, string, string | null][] = [
    ["https://store.example.com/app/730/Night_Boat/?snr=1_5", "store.example.com", "Night Boat"],
    ["https://www.example.org/news/2026/12/the-last-tram.html", "example.org", "the last tram"],
    ["https://example.org/wiki/%E5%B1%B1%E9%A0%82%E7%BA%9C%E8%BB%8A", "example.org", "山頂纜車"],
    // An id says nothing, so what stands before it does, or the site alone.
    ["https://example.org/watch/dQw4w9WgXcQ", "example.org", "watch"], ["https://example.org/p/CxYzAbCdEfG", "example.org", null], ["https://example.org", "example.org", null], ["https://example.org/%E0%A4%A", "example.org", null],
  ];
  for (const [address, site, page] of all) expect(placeOf(address)).toEqual({ site, page });
  expect(shortly("see https://example.org/the-last-tram, then call")).toBe("see example.org · the last tram, then call");
  expect([onlyLink(" https://example.org/a \n"), onlyLink("see https://example.org/a")]).toEqual([true, false]);
});

it("says what was passed on by its own words, else by whose it is, and drops marks that only make a word heavy", () => {
  expect([
    "look [shared reel by @cook https://example.org/r/1 — Noodles at home]", "[shared post by @cook]", "[embed]", "**Nine** at `gate 4`, see https://example.org/hiking",
  ].map(shortly)).toEqual(["look Noodles at home", "A post by @cook", "A card with no words", "Nine at gate 4, see example.org · hiking"]);
  expect(["[shared story]", " [embed] ", "[shared story] nice"].map(onlyShared)).toEqual([true, true, false]);
  expect(piecesOf("[shared reel by @cook https://example.org/r/1]")).toMatchObject([{ leads: "https://example.org/r/1" }]);
});

it("marks inside a word or a sum are no marks for what is heavy", () => {
  expect(["2**10 vs 2**20", "the **blue** key", "**all of it**, now", "這是**重要**的事"].map(shortly)).toEqual(["2**10 vs 2**20", "the blue key", "all of it, now", "這是重要的事"]);
});
