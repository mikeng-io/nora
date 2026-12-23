// The one definition of what a document and a card may hold (docs/design/documents/catalog.md).
// What is checked, the types and the registry that draws them are all read from it. Closed on
// purpose: no block takes HTML, a class, a style or an address other than a web link.
import { defineCatalog } from "@json-render/core";
import { schema } from "@json-render/react/schema";
import { z } from "zod";
import { MERMAID_PLAIN } from "../../../app/src/lib/documents/catalog";
import { placed } from "./ticks";

const text = (max: number) => z.string().min(1).max(max);
const whole = (pattern: string, says: string) => z.string().regex(new RegExp(`^(?:${pattern})(?![\\s\\S])`), says);
const link = whole("https?://[!-~]+", "an http(s) URL").max(2048);
/** Markdown that cannot become a link: none of its three ways to write one, wherever they stand. */
const unlinked = (max: number) => text(max).regex(/^(?![\s\S]*(?:\]\(|\]:|<[^<>\s]*[:@]))/, "no link");
const day = whole("[0-9]{4}-[0-9]{2}-[0-9]{2}", "YYYY-MM-DD");
const clock = whole("(?:[01][0-9]|2[0-3]):[0-5][0-9]", "HH:MM, 24 hours");
const phone = whole("\\+?[0-9][0-9 -]{3,18}[0-9]", "a telephone number");
/** A picture is named by its code in custody, so no document can call another server. */
const picture = { media: whole("[0-9a-f]{6,64}", "a media code or sha256"), alt: text(300) };
const lat = z.number().min(-90).max(90), lng = z.number().min(-180).max(180);
/** Found from the name by Nora's service, never written by a model. */
const place = z.strictObject({ name: text(80), lat: lat.optional(), lng: lng.optional() });
const id = text(200);

export const MARKS = ["note", "good", "care", "late", "risk"] as const;
export type Mark = (typeof MARKS)[number];
const mark = z.enum(MARKS).optional();
export const ANSWERS = ["yes", "maybe", "no", "none"] as const;
export type Answer = (typeof ANSWERS)[number];

const fact = z.strictObject({ label: text(80).optional(), value: text(500), mark });
const row = z.strictObject({
  title: text(300), role: text(80).optional(), note: text(300).optional(), picture: z.strictObject(picture).optional(),
  who: text(40).optional(), tick: z.literal(true).optional(), call: phone.optional(), answer: z.enum(ANSWERS).optional(),
  link: link.optional(), read: day.optional(),
});
/** A card leads to its records and to nothing else, so its rows hold no address and no number to call. */
const cardRow = row.omit({ link: true, call: true });
const stop = z.strictObject({ title: text(200), when: text(60).optional(), text: text(1000).optional(), who: z.array(text(40)).min(1).max(8).optional(), mark, place: place.optional() });
const figure = { label: text(80), detail: text(120).optional(), mark };
const option = { picture: z.strictObject(picture).optional(), facts: z.array(fact).max(12).default([]), best: z.literal(true).optional() };
const oneBest = (options: { best?: true | undefined }[]) => options.filter((o) => o.best).length < 2;
const cell = z.string().max(500);

/** `holds` takes children. `only` is a part of a card alone, `card` the narrower form a block takes in a card, and `inCard` a further form that a card alone may use. */
type Block = { says: string; props: z.ZodType; holds?: true; only?: "card"; card?: z.ZodType; inCard?: z.ZodType };
const list = <T extends z.ZodType>(one: T) => z.union([
  z.strictObject({ title: text(200).optional(), rows: z.array(one).min(1).max(50) }),
  z.strictObject({
    title: text(200).optional(), seats: z.int().min(1).max(20).optional(),
    groups: z.array(z.strictObject({ title: text(120), note: text(120).optional(), rows: z.array(one).max(50) })).min(1).max(40),
  }),
]);

export const blocks = {
  Page: { holds: true, says: "The root of a document", props: z.strictObject({ title: text(200), subtitle: text(300).optional(), cover: z.strictObject(picture).optional() }) },
  Section: { holds: true, says: "A heading over what belongs together", props: z.strictObject({ title: text(200).optional(), number: z.int().min(1).max(99).optional(), text: text(300).optional() }) },
  Grid: { holds: true, says: "Blocks side by side, each on its own panel", props: z.strictObject({ columns: z.int().min(1).max(4).default(2) }) },
  // A code of 20,000 characters still fits inside the longest fence it can need.
  Text: { says: "Prose, lists and code, as Markdown", props: z.strictObject({ text: text(41_000) }), card: z.strictObject({ text: unlinked(16_000) }) },
  Figure: {
    says: "One number: as it is, on the way to a target, or the time left until a date",
    props: z.union([
      z.strictObject({ ...figure, value: text(40) }),
      z.strictObject({ ...figure, value: z.number().min(0).max(1e12), target: z.number().gt(0).max(1e12) }),
      z.strictObject({ ...figure, date: day, time: clock.optional() }),
    ]),
  },
  Facts: { says: "Names and their values, or a value alone", props: z.strictObject({ items: z.array(fact).min(1).max(30) }) },
  List: {
    says: "Rows, alone or in named groups; `seats` is how many a group holds",
    props: list(row), card: list(cardRow),
  },
  Plan: {
    says: "Stops in order; those with a place are drawn on a map of their own",
    props: z.strictObject({ stops: z.array(stop).min(1).max(60) }),
    card: z.strictObject({ stops: z.array(stop.extend({ text: unlinked(1000).optional() })).min(1).max(60) }),
  },
  Pictures: { says: "One picture, or several as a gallery", props: z.strictObject({ caption: text(200).optional(), items: z.array(z.strictObject({ ...picture, caption: text(200).optional() })).min(1).max(12) }) },
  Map: {
    says: "Places without an order, and a route",
    props: z.strictObject({ caption: text(200), places: z.array(place).min(1).max(50), route: z.array(z.strictObject({ lat, lng })).min(2).max(200).optional() }),
    inCard: z.union([
      z.strictObject({ ids: z.array(id).min(1).max(8) }),
      z.strictObject({ at: z.iso.datetime({ offset: true }), people: z.array(id).min(1).max(12) }),
    ]),
  },
  Compare: {
    says: "Options side by side, at most one of them recommended",
    props: z.strictObject({ options: z.array(z.strictObject({ title: text(80), ...option })).min(2).max(4).refine(oneBest, "at most one is recommended") }),
    inCard: z.strictObject({ offer: id, options: z.array(z.strictObject({ id, ...option })).max(4).refine(oneBest, "at most one is recommended").default([]) }),
  },
  Table: {
    says: "Rows under columns, with alignment and totals",
    props: z.strictObject({
      caption: text(200).optional(), columns: z.array(z.string().max(80)).min(1).max(12), rows: z.array(z.array(cell).max(12)).max(200),
      align: z.array(z.enum(["left", "right", "center"])).max(12).optional(), footer: z.array(cell).max(12).optional(),
    }),
  },
  Schedule: {
    says: "Who does what along one axis of time",
    props: z.strictObject({
      caption: text(200), start: clock, end: clock,
      lanes: z.array(z.strictObject({ name: text(40), blocks: z.array(z.strictObject({ from: clock, to: clock, title: text(80), note: text(160).optional(), mark })).max(30) })).min(1).max(12),
    }),
  },
  Chart: {
    says: "One measure on one axis",
    props: z.strictObject({
      kind: z.enum(["bar", "line", "donut"]), title: text(120).optional(), unit: text(20).optional(), caption: text(200),
      data: z.array(z.strictObject({ label: text(40), value: z.number().min(-1e15).max(1e15) })).min(2).max(60),
    }),
  },
  Diagram: { says: "A mechanism or a route, as Mermaid", props: z.strictObject({ source: text(4000).regex(MERMAID_PLAIN, "plain diagram source that starts with a diagram keyword"), caption: text(200) }) },
  Note: { says: "Something not to be missed", props: z.strictObject({ title: text(120), text: text(1000).optional(), mark }) },
  More: {
    says: "Entries closed until they are needed",
    props: z.strictObject({ items: z.array(z.strictObject({ title: text(200), text: text(4000) })).min(1).max(30) }),
    card: z.strictObject({ items: z.array(z.strictObject({ title: text(200), text: unlinked(4000) })).min(1).max(30) }),
  },

  /* What only a card may hold (docs/design/web/cards.md). Each names a record by its id and copies nothing from it. */
  Card: { only: "card", holds: true, says: "The root of a card", props: z.strictObject({ title: text(200).optional(), description: text(300).optional() }) },
  Offer: { only: "card", says: "An offer's options, to pick one", props: z.strictObject({ id }) },
  Draft: { only: "card", says: "The exact words for a room, to approve", props: z.strictObject({ id }) },
  Open: { only: "card", says: "The way to a record's own page", props: z.strictObject({ kind: z.enum(["thread", "person", "place", "document"]), id }) },
} as const satisfies Record<string, Block>;

export type BlockName = keyof typeof blocks;
const all = Object.entries(blocks) as [BlockName, Block][];
export const ALL: readonly (readonly [BlockName, Block])[] = all;
/** The blocks a document and a card share. */
export const SHARED = all.filter(([, b]) => !b.only).map(([name]) => name);

type Given<N extends BlockName> = (typeof blocks)[N]["props"];
/** What a block is given, with its defaults filled in; for a card, in any of its forms. */
export type Props<N extends BlockName> = z.output<Given<N>>;
export type CardProps<N extends "Map" | "Compare"> = z.output<(typeof blocks)[N]["inCard"]>;
type Written<N extends BlockName> = z.input<Given<N>> | ((typeof blocks)[N] extends { inCard: infer C extends z.ZodType } ? z.input<C> : never);
/** One block as it is written, with the blocks inside it. */
export type Node = { [N in BlockName]: { type: N; props: Written<N>; children?: Node[] } }[BlockName];
export type Root = Node & { type: "Page" | "Card"; children: Node[] };

/** One more than a stored document may have, for the panel that a card outside every grid becomes, and that panel's own grid. */
const MAX_DEPTH = 9;
const MAX_NODES = 1000;
const MAX_CHILDREN = 200;

/** Each form a block takes in a card. */
export const cardForms = (b: Block): z.ZodType[] => [b.card ?? b.props, ...(b.inCard ? [b.inCard] : [])];

type Where = "document" | "card";
function checker(where: Where) {
  const node: z.ZodType<Node> = z.lazy(() => z.discriminatedUnion("type", inside as never));
  const made = ([name, b]: [string, Block]) => z.strictObject({
    type: z.literal(name), props: where === "document" ? b.props : z.union(cardForms(b) as [z.ZodType, ...z.ZodType[]]),
    ...(b.holds && { children: z.array(node).max(MAX_CHILDREN).optional() }),
  });
  const inside = all.filter(([name, b]) => name !== "Page" && name !== "Card" && (where === "card" || !b.only)).map(made);
  const root = where === "card"
    ? z.strictObject({ type: z.literal("Card"), props: blocks.Card.props, children: z.array(node).min(1).max(12) })
    : z.strictObject({ type: z.literal("Page"), props: blocks.Page.props, children: z.array(node).max(MAX_CHILDREN) });
  return z.strictObject({ blocks: z.literal(1), root });
}
const checks = { document: checker("document"), card: checker("card") };

/** Whether a tree is small enough to be judged at all. It never recurses, so no depth of nesting can break it. */
function bounded(root: unknown): boolean {
  const open = [{ node: root, depth: 0 }];
  for (let nodes = 0; open.length;) {
    const { node, depth } = open.pop()!;
    if (typeof node !== "object" || node === null) continue;
    if (++nodes > MAX_NODES || depth > MAX_DEPTH) return false;
    const { children } = node as { children?: unknown };
    if (Array.isArray(children)) for (const child of children.slice(0, MAX_CHILDREN + 1)) open.push({ node: child, depth: depth + 1 });
  }
  return true;
}

/** Reads a document or a card written in blocks, or null for one the portal refuses. */
export function parseBlocks(input: unknown, where: Where): Root | null {
  if (!bounded((input as { root?: unknown } | null)?.root)) return null;
  const read = checks[where].safeParse(input);
  return read.success ? placed(read.data.root as Root) : null;
}

export const catalog = defineCatalog(schema, {
  components: Object.fromEntries(all.map(([name, b]) => [name, { props: b.inCard ? z.union([b.props, b.inCard]) : b.props, description: b.says }])),
  actions: {},
});
