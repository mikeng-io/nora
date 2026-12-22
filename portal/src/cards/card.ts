// What a card may hold (docs/design/web/cards.md): the document catalogue's components, and the few
// that name a record or an offer. Those few are proposed here until the shared catalogue marks them.
import { defineCatalog } from "@json-render/core";
import { schema } from "@json-render/react/schema";
import { z } from "zod";
import { components, parseDocument, type DocumentNode } from "../documents/catalog";

const id = z.string().min(1).max(200);

/** Each names a record by its id and copies nothing from it: the portal fills it in when it is read. */
export const records = {
  Places: { props: z.strictObject({ ids: z.array(id).min(1).max(8) }), description: "Places side by side on a map" },
  Moment: { props: z.strictObject({ at: z.iso.datetime({ offset: true }), people: z.array(id).min(1).max(12) }), description: "Where people were at one moment, opened on the map" },
  Offer: { props: z.strictObject({ id }), description: "An offer's options, to pick one" },
  Draft: { props: z.strictObject({ id }), description: "The exact words for a room, to approve" },
  Open: { props: z.strictObject({ kind: z.enum(["thread", "person", "place", "document"]), id }), description: "The way to a record's own page" },
};

export const catalog = defineCatalog(schema, { components: { ...components, ...records }, actions: {} });

type RecordNode = { [K in keyof typeof records]: { type: K; props: z.infer<(typeof records)[K]["props"]> } }[keyof typeof records];
/** The card itself, with its parts one under the other. */
export type Card = { version: 1; root: { type: "Card"; props: { title?: string; description?: string }; children: (DocumentNode | RecordNode)[] } };

const shell = z.strictObject({
  version: z.literal(1),
  root: z.strictObject({ type: z.literal("Card"), props: components.Card.props, children: z.array(z.unknown()).min(1).max(12) }),
});
const record = z.union(Object.entries(records).map(([type, { props }]): z.ZodType => z.strictObject({ type: z.literal(type), props })));

/** Reads a card, or null for one the portal refuses: its message then stands on its words alone. */
export function parseCard(input: unknown): Card | null {
  const card = shell.safeParse(input);
  if (!card.success) return null;
  const { root } = card.data;
  const children = root.children.map((child) => {
    const named = record.safeParse(child);
    if (named.success) return named.data as RecordNode;
    const drawn = parseDocument({ version: 1, root: { type: "Page", props: { title: "card" }, children: [child] } });
    return drawn.ok ? drawn.doc.root.children[0]! : null;
  });
  return children.includes(null) ? null : ({ version: 1, root: { ...root, children } } as Card);
}
