import { act } from "react";
import { createRoot } from "react-dom/client";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import corpus from "../../../nora/documents/corpus.json";
import { DEMOS } from "../../../app/src/lib/documents/demos/index";
import type { Root } from "../blocks/blocks";
import { number } from "../blocks/parts";
import { writtenDay } from "../time";
import { parseDocument, type DocumentNode } from "./catalog";
import { DocumentView, readDocument } from "./render";
import { everything, maker } from "./testing";
import { onceDone } from "../testWait";

// It draws nothing here, so a diagram shows its source, as it does wherever it cannot be drawn.
vi.mock("mermaid", () => ({ default: { initialize: () => {}, render: () => Promise.reject(new Error("no canvas")) } }));

type Leaf = { key: string; value: string | number; of: string };
/** Everything a document says, block by block: each text and number with the name of the input it was given to. */
function said(node: DocumentNode, into: Leaf[] = []): Leaf[] {
  const walk = (v: unknown, key: string): void => {
    if (typeof v === "string" || typeof v === "number") into.push({ key, value: v, of: node.type });
    else if (v && typeof v === "object") for (const [k, inner] of Object.entries(v)) walk(inner, Array.isArray(v) ? key : k);
  };
  walk(node.props, "");
  node.children?.forEach((child) => said(child, into));
  return into;
}
const stored = (given: unknown) => { const read = parseDocument(given); if (!read.ok) throw new Error(read.reason); return read.doc.root as unknown as DocumentNode; };
const MARKS = { info: "note", success: "good", warning: "care", danger: "risk" } as Record<string, string>;
/** The marks a document should show: a tone that says nothing has none, and neither has the one a progress has by itself. */
const marks = (all: Leaf[]) => all.filter((l) => l.key === "tone" && !(l.of === "Progress" && l.value === "info")).flatMap((l) => MARKS[l.value] ?? []).sort();
const ANSWERS: Record<string, string> = { confirmed: "yes", pending: "maybe", declined: "no" };

const written: [string, unknown][] = [
  ...Object.entries(corpus.valid), ...Object.entries(DEMOS),
  ...everything({ optional: true, many: 3 }).map((d, i): [string, unknown] => [`everything ${i}`, d]), ...everything({ optional: false, many: 1 }).map((d, i): [string, unknown] => [`only what must be ${i}`, d]),
];

describe("a document in the stored form", () => {
  it.each(written)("keeps every word, number, picture, person, status and date as blocks: %s", (_, given) => {
    const blocks = readDocument(given), before = said(stored(given));
    expect(blocks).not.toBeNull();
    const after = said(blocks as Root as unknown as DocumentNode);
    const left = after.map((l) => l.value);
    for (const { key, value, of } of before) {
      if (key === "tone" || key === "status") continue;
      const at = of === "Code" ? left.findIndex((v) => String(v).includes(String(value))) : left.indexOf(value);
      expect(at, `${of}.${key}: ${value}`).toBeGreaterThanOrEqual(0);
      if (of !== "Code") left.splice(at, 1);
    }
    expect(after.filter((l) => l.key === "mark").map((l) => l.value).sort()).toEqual(marks(before));
    const seats = JSON.stringify(stored(given)).match(/"seats":\[\{/) ? after.filter((l) => l.key === "answer" && l.value !== "none").map((l) => l.value).sort() : [];
    expect(seats).toEqual(before.filter((l) => l.key === "status").map((l) => ANSWERS[l.value]).sort());
  });

  it("is still opened at the most that its form allows", () => {
    for (const how of [{ optional: true, many: 60, long: true }, { optional: true, many: 60 }]) {
      const { block, page } = maker(how);
      for (const name of ["Section", "Card", "Grid"] as const) for (const leaf of ["Table", "Seating", "Checklist", "Timeline", "Schedule", "Map", "Code", "Accordion"] as const) {
        const given = page([block(name, [block(leaf)])]);
        expect(parseDocument(given), leaf).toMatchObject({ ok: true });
        expect(readDocument(given), `${name} ${leaf}`).not.toBeNull();
      }
    }
    const worst = { version: 1, root: { type: "Page", props: { title: "T" }, children: [{ type: "Code", props: { text: "~".repeat(10_000) + "`".repeat(10_000), language: "~".repeat(30) } }] } };
    expect(readDocument(worst)).not.toBeNull();
    // As many nodes as may be, each a card outside every grid.
    const { block, page } = maker({ optional: true, many: 1 });
    const cards = page([0, 1, 2].map(() => block("Section", Array.from({ length: 165 }, () => block("Card")))));
    expect(parseDocument(cards)).toMatchObject({ ok: true });
    expect(readDocument(cards)).not.toBeNull();
  });

  it.each(corpus.invalid.map((c) => [c.label, c.doc] as const))("is not drawn with %s", (_, given) => expect(readDocument(given)).toBeNull());
});

describe("on the page", () => {
  let box: HTMLElement, undo: () => Promise<void>;
  async function open(given: unknown) {
    const root = createRoot(box = document.createElement("div"));
    undo = () => act(async () => root.unmount());
    await act(async () => root.render(<DocumentView id="d" root={readDocument(given)} blobs={[]} />));
    await vi.waitFor(() => onceDone(() => expect(box.querySelector("[data-drawing]")).toBeNull()));
    // A figure that rolls is written out beside its wheels.
    box.querySelectorAll(".digits > [aria-hidden]").forEach((e) => e.remove());
    const links = [...box.querySelectorAll("a")].map((a) => a.getAttribute("href"));
    const whole = [box.textContent, ...links, ...[...box.querySelectorAll("[role=img]")].map((e) => e.getAttribute("aria-label"))].join("\n");
    return whole.replace(/\s+/g, " ");
  }
  beforeEach(() => {
    vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
    vi.stubGlobal("fetch", () => Promise.reject(new Error("offline")));
    vi.stubGlobal("IntersectionObserver", class { constructor(private readonly tell: (e: object[]) => void) {} observe() { this.tell([{ isIntersecting: true }]); } disconnect() {} });
  });
  afterEach(async () => { await undo(); vi.unstubAllGlobals(); });

  /** What the page writes in its reader's words rather than as it was given, and what it shows by where it stands. */
  const shown = ({ key, value, of }: Leaf): string | null => {
    if (["tone", "status", "align", "kind", "columns", "lat", "lng", "media"].includes(key) || (of === "Grid" && key === "columns")) return null;
    if (key === "capacity" || typeof value === "number") return number(value as number);
    if (key === "date" || key === "asOf") return writtenDay(value, key === "date");
    return value.replace(/\*\*|`|(^|\n)- /g, (m) => (m.startsWith("\n") ? "\n" : "")).replace(/\*(?=\S)|(?<=\S)\*/g, "").replace(/\s+/g, " ").trim();
  };
  const reader = [...Object.entries(DEMOS), ...everything({ optional: true, many: 3 }).map((d, i): [string, unknown] => [`everything ${i}`, d])] as [string, unknown][];
  it.each(reader)("everything it says is there to be read, in its order: %s", async (_, given) => {
    const text = await open(given), all = said(stored(given));
    for (const leaf of all) { const words = shown(leaf); if (words) expect(text, `${leaf.of}.${leaf.key}`).toContain(words); }
    expect([...box.querySelectorAll(".bk-mark")].map((m) => m.getAttribute("data-mark")).sort()).toEqual(marks(all));
    // The first new word of each input, by where it stands on the page.
    const titles = all.filter((l) => ["title", "key", "caption"].includes(l.key) && /^w\d+q$/.test(String(l.value)) && ["Section", "KeyValue", "Accordion", "Callout"].includes(l.of)).map((l) => text.indexOf(`${l.value}`));
    expect(titles).toEqual([...titles].sort((a, b) => a - b));
  });

  it("each text of a document is read from the side its own script begins at", async () => {
    for (const given of everything({ optional: true, many: 2 })) {
      await open(given);
      const words = document.createTreeWalker(box, NodeFilter.SHOW_TEXT), without: string[] = [];
      while (words.nextNode()) { const at = words.currentNode.parentElement!; if (/w\d+q/.test(words.currentNode.textContent!) && !at.closest("[dir=auto], .bk-code")) without.push(at.outerHTML.slice(0, 120)); }
      expect(without).toEqual([]);
      await undo();
    }
  });

  it("plain words stay plain, code stays code, and a cell past the last heading is there", async () => {
    const plain = "1. *not a list* <b>nor bold</b> & [no](https://example.com) link";
    const code = "~~~\n```\n<script>alert(1)</script>\n~~~~";
    const text = await open({ version: 1, root: { type: "Page", props: { title: plain, subtitle: plain }, children: [
      { type: "Card", props: { title: plain, description: plain } }, { type: "Callout", props: { title: plain, text: plain } },
      { type: "Code", props: { language: "C++ `x` ~y", text: code } }, { type: "Table", props: { columns: ["a"], rows: [["b", "past the end"]] } },
      { type: "Markdown", props: { text: "<img src=x onerror=alert(1)> [run](javascript:alert(1)) ![a view](https://example.com/a.png)" } },
    ] } });
    expect(text.split(plain)).toHaveLength(7);
    expect(box.querySelector("pre")!.textContent!.trimEnd()).toBe(code);
    for (const words of ["C++ `x` ~y", "past the end", "a view", "<img src=x onerror=alert(1)>"]) expect(text).toContain(words);
    expect(box.querySelectorAll("img, script, a")).toHaveLength(0);
  });

  it("a panel never stands inside another, however deep the grids and cards are", async () => {
    for (const given of everything({ optional: true, many: 1 }).slice(-3)) {
      await open(given);
      expect(box.querySelectorAll(".bk-panel").length).toBeGreaterThan(0);
      expect(box.querySelectorAll(".bk-panel .bk-panel")).toHaveLength(0);
      await undo();
    }
  });
});
