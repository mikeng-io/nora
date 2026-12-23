import { describe, expect, it } from "vitest";
import * as merged from "../api/sample/merged";
import { sampleLines } from "../api/sample/proposed";
import { readDocument } from "../documents/render";
import { layOut } from "./axis";
import { parseBlocks, SHARED } from "./blocks";

const card = (...children: unknown[]) => ({ blocks: 1, root: { type: "Card", props: {}, children } });
const page = (...children: unknown[]) => ({ blocks: 1, root: { type: "Page", props: { title: "T" }, children } });
const block = (type: string, props: object, more: object = {}) => ({ type, props, ...more });
const options = (...best: true[]) => [0, 1, 2].map((i) => ({ title: `o${i}`, facts: [{ value: "x" }], ...(best[i] && { best: true }) }));
const NAMED = {
  "places by their ids": block("Map", { ids: ["place-a"] }), "people at a moment": block("Map", { at: "2026-12-22T10:00:00Z", people: ["person-a"] }), "an offer's options side by side": block("Compare", { offer: "offer-1" }),
  "an offer": block("Offer", { id: "offer-1" }), "a draft": block("Draft", { id: "draft-1" }), "the way to a record": block("Open", { kind: "thread", id: "thread-1" }),
};

describe("what may be drawn", () => {
  it("documents and cards share the same 17 blocks", () => {
    expect(SHARED).toEqual(["Page", "Section", "Grid", "Text", "Figure", "Facts", "List", "Plan", "Pictures", "Map", "Compare", "Table", "Schedule", "Chart", "Diagram", "Note", "More"]);
    const note = block("Note", { title: "a" });
    expect(parseBlocks(page(note), "document")?.children).toEqual([note]);
    expect(parseBlocks(card(note), "card")?.children).toEqual([note]);
  });

  it.each(Object.entries(NAMED))("only a card may hold %s, inside another block too", (_, given) => {
    for (const held of [given, block("Grid", {}, { children: [given] })]) {
      expect(parseBlocks(card(held), "card")).not.toBeNull();
      expect(parseBlocks(page(held), "document")).toBeNull();
    }
  });

  it.each([
    ["a block nobody defined", block("Button", { text: "Pay" })],
    ["a class", block("Text", { text: "x", className: "fixed" })],
    ["a style", block("Section", { style: "color:red" })],
    ["HTML given as such", block("Text", { html: "<b>x</b>" })],
    ["an operation of its own", block("Note", { title: "a" }, { on: { click: "approve" } })],
    ["children on what holds none", block("Note", { title: "a" }, { children: [] })],
    ["words put under a record's name", block("Offer", { id: "offer-1", question: "Pay now?" })],
    ["a link that runs something", block("List", { rows: [{ title: "x", link: "javascript:alert(1)" }] })],
    ["a link to this origin", block("List", { rows: [{ title: "x", link: "/v1/management/operations" }] })],
    ["a number to call that is a link", block("List", { rows: [{ title: "x", call: "tel:5550" }] })],
    ["a picture from an address", block("Pictures", { items: [{ media: "https://evil.example/i.png", alt: "x" }] })],
    ["a picture that nobody described", block("Pictures", { items: [{ media: "abcdef" }] })],
    ["a diagram that links", block("Diagram", { caption: "c", source: 'flowchart LR\n  A-->B\n  click B "//evil.example"' })],
    ["a figure with two kinds of number", block("Figure", { label: "a", value: "1", date: "2027-01-01" })],
    ["two options recommended", block("Compare", { options: options(true, true) })],
    ["one part refused among good ones", block("Grid", {}, { children: [block("Note", { title: "a" }), block("Table", { columns: [] })] })],
  ])("neither a document nor a card may hold %s", (_, given) => {
    expect(parseBlocks(page(given), "document")).toBeNull();
    expect(parseBlocks(card(given), "card")).toBeNull();
  });

  it("nothing is judged that is too deep or too much, and nothing else is a card", () => {
    let deep: object = block("Note", { title: "a" });
    for (let i = 0; i < 5000; i++) deep = block("Grid", {}, { children: [deep] });
    const many = Array.from({ length: 6 }, () => block("Grid", {}, { children: Array.from({ length: 190 }, () => block("Note", { title: "a" })) }));
    for (const given of [page(deep), page(...many), card(), "compare", null, { ...card(block("Note", { title: "a" })), blocks: 2 }]) {
      expect(parseBlocks(given, "document")).toBeNull();
      expect(parseBlocks(given, "card")).toBeNull();
    }
  });
});

describe("the sample", () => {
  it("shows only cards and documents that pass the checkers, in every version", () => {
    let before: string | null = null, cards = 0;
    do {
      const read: ReturnType<typeof sampleLines> = sampleLines(before);
      for (const line of read.items) if (line.card) (cards++, expect(parseBlocks(line.card.spec, "card"), line.id).not.toBeNull());
      before = read.next_cursor ?? null;
    } while (before);
    expect(cards).toBeGreaterThan(0);
    const used = new Set<string>();
    for (const { id, revision } of merged.documents().payload!.items) for (let n = revision; n > 0; n--) {
      const root = readDocument(merged.revision(id, n)!.payload!.spec);
      expect(root, `${id} ${n}`).not.toBeNull();
      JSON.stringify(root, (key, v: unknown) => (key === "type" && used.add(String(v)), v));
    }
    expect([...used].sort()).toEqual([...SHARED].sort());
  });
});

describe("a schedule's axis", () => {
  const laid = (start: string, end: string, ...blocks: [string, string][]) => {
    const { times, lanes, heights } = layOut({ caption: "c", start, end, lanes: [{ name: "a", blocks: blocks.map(([from, to]) => ({ from, to, title: "t" })) }] });
    return { times, heights, tracks: lanes[0]!.tracks, at: lanes[0]!.blocks.map((b) => [times[b.row], times[b.end], b.track]) };
  };
  it("has a line for every time that is written, and what overlaps lies side by side", () =>
    expect(laid("08:00", "12:00", ["09:30", "11:00"], ["09:00", "10:00"], ["11:00", "12:00"])).toMatchObject({
      times: ["08:00", "09:00", "09:30", "10:00", "11:00", "12:00"], tracks: 2, at: [["09:00", "10:00", 0], ["09:30", "11:00", 1], ["11:00", "12:00", 0]],
    }));
  it("grows to hold what lies outside it", () => expect(laid("09:00", "10:00", ["08:00", "08:30"], ["11:00", "12:00"]).times).toEqual(["08:00", "08:30", "09:00", "10:00", "11:00", "12:00"]));
  it("goes on past midnight", () => expect(laid("22:00", "02:00", ["23:30", "00:30"], ["01:00", "02:00"])).toMatchObject({ times: ["22:00", "23:30", "00:30", "01:00", "02:00"], at: [["23:30", "00:30", 0], ["01:00", "02:00", 0]] }));
  it("shows what takes no time at all", () => expect(laid("08:00", "09:00", ["08:30", "08:30"])).toMatchObject({ times: ["08:00", "08:30", null, "09:00"], at: [["08:30", null, 0]] }));
});
