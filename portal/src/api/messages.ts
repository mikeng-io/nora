// The person's portal room, read and written through Nora's API.
import { acted, api, read, type Schemas } from "./client";
import { sampled } from "./demo";
import type { Act, AskedAbout, Quoted, Read } from "./proposed";

/** What a line carries beside its words. Nora serves none of it yet, so only the sample has it. */
export type Extras = { about: AskedAbout | null; quote: Quoted | null; card: unknown };
/** Whether a message may name what it is about and the line it answers, apart from its words. */
export const refers = sampled;
/** The longest message Nora takes, in characters. */
export const LONGEST = 4_000;

/** One line of the room. A card is read by its own checker (cards/card.ts), so it is carried unread. */
export type PortalLine = Extras & { id: string; from: "person" | "nora"; text: string; at: string; files: number };
/** Lines in the order they were said, and what to ask with for those before them. */
export type PortalLines = { lines: PortalLine[]; before: string | null };

export type SaidLine = Schemas["MessageItem"] & Partial<Extras>;
const asLine = ({ id, said_by, said_at, text, attachments, about = null, quote = null, card = null }: SaidLine): PortalLine =>
  ({ id, from: said_by, at: said_at, text: text ?? "", files: attachments.length, about, quote, card });

/** The latest lines, or those before a place that an earlier read gave. */
export async function portalLines(cursor: string | null): Promise<Read<PortalLines>> {
  const { outcome, when, payload } = await read(api.GET("/v1/graph/messages", { params: { query: { room: "portal", ...(cursor && { cursor }) } } }));
  return { outcome, when, payload: payload && { lines: payload.items.map(asLine).reverse(), before: payload.next_cursor ?? null } };
}

/** Says it to Nora in this person's name. The same id sent again is the same message; `line` is what the room calls it. */
export async function send(person: string, { id, text, about, quote }: { id: string; text: string } & Omit<Extras, "card">): Promise<Act & { line?: string }> {
  const answer = await api.POST("/v1/intake/operations", {
    params: { header: { "Nora-Person": person } }, body: { id, kind: "message", text, reply_to: null, ...(refers && { about, quote }) },
  });
  const act = await acted(Promise.resolve(answer));
  const said = answer.data?.payload;
  return { ...act, ...(said && "message_id" in said && { line: said.message_id }) };
}
