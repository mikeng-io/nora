import { describe, expect, it } from "vitest";
import * as merged from "../api/sample/merged";
import { sampleProposed } from "../api/sample/proposed";
import { parseDocument } from "../documents/catalog";
import { parseCard } from "./card";

const card = (...children: unknown[]) => ({ version: 1, root: { type: "Card", props: {}, children } });
const offer = { type: "Offer", props: { id: "offer-1" } };

describe("a card", () => {
  it("may hold the document catalogue's components beside records named by id", () => {
    const stat = { type: "Stat", props: { label: "Seats", value: "8" } };
    expect(parseCard(card(stat, offer))?.root.children).toEqual([{ ...stat, props: { ...stat.props, tone: "neutral" } }, offer]);
  });

  it.each([
    ["a component nobody defined", card({ type: "Button", props: { text: "Pay" } })],
    ["words put under a record's name", card({ type: "Offer", props: { id: "offer-1", question: "Pay now?" } })],
    ["an operation of its own", card({ ...offer, on: { click: "approve" } })],
    ["one part refused among good ones", card(offer, { type: "Table", props: { columns: [] } })],
    ["a record hidden inside a container", card({ type: "Grid", props: {}, children: [offer] })],
    ["a link that runs something", card({ type: "Sources", props: { items: [{ title: "x", url: "javascript:alert(1)" }] } })],
    ["nothing in it", card()],
    ["another shape altogether", "compare"],
  ])("is refused with %s", (_, given) => expect(parseCard(given)).toBeNull());
});

describe("the sample", () => {
  it("shows only cards and documents that pass the checkers", async () => {
    let before: string | null = null;
    let cards = 0;
    do {
      const page: Awaited<ReturnType<typeof sampleProposed.portalLines>> = await sampleProposed.portalLines(before);
      for (const line of page.payload!.lines) if (line.card) (cards++, expect(parseCard(line.card), line.id).not.toBeNull());
      before = page.payload!.earlier ? page.payload!.lines[0]!.id : null;
    } while (before);
    expect(cards).toBeGreaterThan(0);
    for (const { id } of merged.documents().payload!.items) expect(parseDocument(merged.documentItem(id)!.payload!.spec), id).toMatchObject({ ok: true });
  });
});
