// The person's portal room, read and written through Nora's API.
import { en } from "../i18n/en";
import { acted, api, read, type Schemas } from "./client";
import type { Act, AskedAbout, Read } from "./types";

/** The part of a line of hers that can be used. */
export type LineCard = Schemas["MessageCard"];
/** Whether she can read one of them for the conversation. What a rule here leaves out she would be told is not there: a thread without words, another room's document, a row whose words stay where they were said. A person or a place has no such rule. */
export const askable = {
  thread: ({ text }: Pick<Schemas["ThreadItem"], "text">) => !!text,
  document: ({ platform }: Pick<Schemas["DocumentItem"], "platform">) => platform === "portal",
  row: ({ kind, form, text, attached }: Pick<Schemas["Holding"], "kind" | "form" | "text" | "attached">) => !!text || !!attached.length || ((kind === "item" || kind === "aggregate") && form !== "message" && form !== "media"),
};
/** The longest message Nora takes, in characters. */
export const LONGEST = 4_000;

/** The line of hers that a message answers, and the words picked out of it; none are all of it, or are no longer there. */
export type Answered = { line: string; part: string | null };
/** The same before it is sent: from where to where the picked words stand in her line. */
export type Answering = { line: string; part: [from: number, to: number] | null };

/** A file that goes with a message, by the key it was sent in under. A voice note has no name. */
export type Carried = { key: string; name: string | null; type: string; size: number; voice: boolean };
/** A file of a line, as Nora reads it back. */
export type LineFile = Schemas["MessageAttachment"];

/** Where the answer that a line of theirs is owed stands. It never says why one ended. */
export type AnswerState = Schemas["MessageAnswer"]["state"];
/** What she is doing about a line while she works on it. */
export type AnswerStep = NonNullable<Schemas["MessageAnswer"]["step"]>;

/** One line of the room. A card is checked where it is drawn (blocks/blocks.ts), so it is carried unread. */
export type PortalLine = { about: AskedAbout | null; id: string; from: "person" | "nora"; text: string; at: string; files: LineFile[]; answers: Answered | null; answer: AnswerState | null; step: AnswerStep | null; /** While it waits: what she lacks to answer it. */ waitsFor?: Schemas["MessageAnswer"]["waits_for"]; card: LineCard | null; /** Said aloud in a call, and how it ended; null where it was written. */ spoken: Schemas["MessageItem"]["spoken"]; /** Whether the camera was on while it was; null where nobody knows. */ camera: Schemas["MessageItem"]["camera"] };
/** Lines in the order they were said, and what to ask with for those before them. */
export type PortalLines = { lines: PortalLine[]; before: string | null };

/** A page left open while Nora is renewed may hear a step that it has no words for. */
const stepOf = (step: AnswerStep | null | undefined) => (step && `talk.step.${step}` in en ? step : null);

export type SaidLine = Schemas["MessageItem"];
const asLine = ({ id, author, sent_at, text, attachments, reply_to: to, answer, about, card = null, spoken = null, camera = null }: SaidLine): PortalLine =>
  ({ id, from: author, at: sent_at, text: text ?? "", files: attachments, answers: to ? { line: to.message_id, part: to.part ?? null } : null, answer: answer?.state ?? null, step: stepOf(answer?.step), waitsFor: answer?.waits_for ?? null, about: about ? { kind: about.kind, id: about.id, label: about.name ?? "" } : null, card, spoken, camera });

/** The latest lines, or those before a place that an earlier read gave. */
export async function portalLines(cursor: string | null): Promise<Read<PortalLines>> {
  const { outcome, when, payload } = await read(api.GET("/v1/graph/messages", { params: { query: { room: "portal", ...(cursor && { cursor }) } } }));
  return { outcome, when, payload: payload && { lines: payload.items.map(asLine).reverse(), before: payload.next_cursor ?? null } };
}

/** The words that were picked, out of her line again: the device keeps only where they stand, and a message sent twice must be the same to the letter. */
export async function pickedAgain({ line, part }: Answering, atHand: PortalLine[]): Promise<Answered> {
  let hers = atHand.find((l) => l.id === line);
  for (let from: string | null | undefined = null; part && !hers && from !== undefined;) {
    const { payload } = await portalLines(from);
    hers = payload?.lines.find((l) => l.id === line);
    from = payload?.before ?? undefined;
  }
  return { line, part: (part && hers?.text.slice(...part)) || null };
}

/** What became of a message; it is taken whole or not at all. */
export type Sent = { outcome: Exclude<Act["outcome"], "incomplete">; line?: string };

/** Says it to Nora in this person's name. The same id sent again is the same message; `line` is what the room calls it. */
export async function send(person: string, { id, text, about, answers, files }: { id: string; text: string; files?: Carried[] } & Pick<PortalLine, "about" | "answers">): Promise<Sent> {
  const answer = await api.POST("/v1/intake/operations", {
    params: { header: { "Nora-Person": person } }, body: { id, kind: "message", text, reply_to: answers && { message_id: answers.line, part: answers.part }, ...(about && { about: { kind: about.kind, id: about.id } }), ...(files && { attachments: files.map(({ key, name, voice }) => ({ key, name, voice })) }) } as Schemas["message_operations.message"],
  });
  const { outcome } = await acted(Promise.resolve(answer));
  // She may have it from an earlier try whose answer was lost: once her line is gone, its words cannot be sent again as they were.
  const had = outcome === "rejected" && answers ? await read(api.GET("/v1/intake/operations/{id}", { params: { path: { id } } })) : null;
  const said = had ? had.payload : answer.data?.payload;
  return { outcome: had?.payload ? "complete" : outcome === "incomplete" ? "unavailable" : outcome, ...(said && said.kind === "message" && { line: said.subject }) };
}
