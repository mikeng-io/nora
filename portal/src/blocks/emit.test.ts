// The files Nora reads of the blocks, kept to their one definition. After a change to blocks.ts:
// NORA_WRITE_CARD_BLOCKS=1 npx vitest run src/blocks/emit.test.ts
import { readFileSync, writeFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { parseBlocks } from "./blocks";
import { cardPrompt, cardSchema, EXAMPLE, PERSON } from "./emit";

const block = (type: string, props: object, more: object = {}) => ({ type, props, ...more });
const card = (...children: unknown[]) => ({ blocks: 1, root: { type: "Card", props: {}, children } });
const sha = "a".repeat(64);

/** Cards that are taken and cards that are refused, here and by Nora's own checker. */
const VALID: Record<string, unknown> = {
  example: EXAMPLE,
  "somebody introduced": PERSON,
  "a figure of each kind": card(block("Figure", { label: "a", value: "1" }), block("Figure", { label: "a", value: 1, target: 2 }), block("Figure", { label: "a", date: "2027-01-01", time: "09:30" })),
  "facts and rows": card(block("Facts", { items: [{ value: "x", mark: "care" }] }), block("List", { rows: [{ title: "x", answer: "yes", tick: true }] }), block("List", { seats: 4, groups: [{ title: "g", rows: [{ title: "x" }] }] })),
  "a plan with a place": card(block("Plan", { stops: [{ title: "x", when: "10:00", place: { name: "Star Ferry Pier" } }] })),
  pictures: card(block("Pictures", { items: [{ media: sha, alt: "x" }] })),
  "tables, times and measures": card(block("Table", { columns: ["a", "b"], rows: [["1", "2"]] }), block("Schedule", { caption: "c", start: "09:00", end: "12:00", lanes: [{ name: "n", blocks: [{ from: "09:00", to: "10:00", title: "t" }] }] }), block("Chart", { kind: "bar", caption: "c", data: [{ label: "a", value: 1 }, { label: "b", value: -2.5 }] })),
  "one block inside another": card(block("Section", { title: "s" }, { children: [block("Grid", {}, { children: [block("Text", { text: "x" }), block("Note", { title: "n" })] })] })),
  "a diagram and entries": card(block("Diagram", { caption: "c", source: "flowchart LR\n  A-->B" }), block("More", { items: [{ title: "t", text: "x" }] })),
  "people at a moment": card(block("Map", { at: "2026-12-22T10:00:00+08:00", people: ["p"] })),
  "named public places": card(block("Map", { caption: "c", places: [{ name: "Star Ferry Pier" }] })),
  "words that only look like a link": card(block("Text", { text: "`row[0]`, [x], a < b: c > d\n\n- [ ] (later)" })),
  "every record": card(...["thread", "person", "place", "document"].map((kind) => block("Open", { kind, id: "h" })), block("Map", { ids: ["h"] }), block("Offer", { id: "h" }), block("Draft", { id: "h" }), block("Compare", { offer: "h", options: [{ id: "o", facts: [{ value: "x" }] }] })),
};
const INVALID: Record<string, unknown> = {
  "no children": card(),
  "a document": { blocks: 1, root: block("Page", { title: "t" }, { children: [] }) },
  "a card in a card": card(block("Card", {}, { children: [block("Note", { title: "a" })] })),
  "another version": { ...card(block("Note", { title: "a" })), blocks: 2 },
  "a key beside the root": { ...card(block("Note", { title: "a" })), state: {} },
  "a block nobody defined": card(block("Button", { text: "Pay" })),
  "a class": card(block("Text", { text: "x", className: "fixed" })),
  "a style": card(block("Section", { style: "color:red" })),
  "HTML given as such": card(block("Text", { html: "<b>x</b>" })),
  "an operation of its own": card(block("Note", { title: "a" }, { on: { click: "approve" } })),
  "children on what holds none": card(block("Note", { title: "a" }, { children: [] })),
  "words under a record's name": card(block("Open", { kind: "thread", id: "h", title: "Paid" })),
  "words under an offer's name": card(block("Compare", { offer: "h", options: [{ id: "o", title: "Free" }] })),
  "a kind of record nobody defined": card(block("Open", { kind: "operation", id: "h" })),
  "a row with a link": card(block("List", { rows: [{ title: "x", link: "https://example.com/a" }] })),
  "a row in a group with a link": card(block("List", { groups: [{ title: "g", rows: [{ title: "x", link: "https://example.com/a" }] }] })),
  "a row with a number to call": card(block("List", { rows: [{ title: "x", call: "+852 0000 0000" }] })),
  "a link in words": card(block("Text", { text: "one\n\n[pay](https://example.com/a)" })),
  "a number to call in words": card(block("More", { items: [{ title: "t", text: "[call](tel:00000000)" }] })),
  "a mail address in words": card(block("Plan", { stops: [{ title: "s", text: "<mailto:a@example.com>" }] })),
  "a mail address between angles": card(block("Text", { text: "write to <a@example.com>" })),
  "a link given further down": card(block("Text", { text: "[pay]\n\n[pay]: https://example.com/a" })),
  "a picture in words": card(block("Text", { text: "![x](https://example.com/i.png)" })),
  "an address between angles": card(block("Text", { text: "<https://example.com/a>" })),
  "a picture from an address": card(block("Pictures", { items: [{ media: "https://example.com/i.png", alt: "x" }] })),
  "a diagram that links": card(block("Diagram", { caption: "c", source: 'flowchart LR\n  A-->B\n  click B "//example.com"' })),
  "a figure with two kinds of number": card(block("Figure", { label: "a", value: "1", date: "2027-01-01" })),
  "two options recommended": card(block("Compare", { options: [{ title: "a", best: true }, { title: "b", best: true }] })),
  "a moment with no offset": card(block("Map", { at: "2026-12-22T10:00:00", people: ["p"] })),
  "a moment in other digits": card(block("Map", { at: "２０２６-12-22T10:00:00Z", people: ["p"] })),
  "one part refused among good ones": card(block("Grid", {}, { children: [block("Note", { title: "a" }), block("Table", { columns: [] })] })),
};

const here = import.meta.url;
const at = (name: string) => new URL(`../../../nora/documents/${name}`, here);
const files = {
  "card.schema.json": () => `${JSON.stringify(cardSchema(), null, 1)}\n`,
  "card-prompt.md": cardPrompt,
  "card-corpus.json": () => `${JSON.stringify({ valid: VALID, invalid: INVALID }, null, 1)}\n`,
};

describe("what Nora reads of the blocks", () => {
  it.each(Object.entries(files))("%s is the one this definition writes", (name, written) => {
    if (process.env.NORA_WRITE_CARD_BLOCKS === "1") writeFileSync(at(name), written());
    expect(readFileSync(at(name), "utf8")).toBe(written());
  });
  it.each(Object.entries(VALID))("a card with %s is taken", (_, given) => expect(parseBlocks(given, "card")).not.toBeNull());
  it.each(Object.entries(INVALID))("a card with %s is refused", (_, given) => expect(parseBlocks(given, "card")).toBeNull());
});
