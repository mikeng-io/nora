// What came with a message: a picture, a voice message, a file. Nora says what it is and, where she looked, what it shows.
import { AudioLines, File, FileText, Film, Image, Mic, Sticker, Vote, type LucideIcon } from "lucide-react";
import type { Schemas } from "../api/client";
import { t, type MessageKey } from "../i18n";

export type SentWith = Schemas["SentWith"];
const KINDS: Record<SentWith["kind"], [LucideIcon, MessageKey]> = {
  image: [Image, "sent.image"], gif: [Film, "sent.gif"], video: [Film, "sent.video"], audio: [AudioLines, "sent.audio"], voice: [Mic, "sent.voice"],
  document: [FileText, "sent.document"], file: [File, "sent.file"], sticker: [Sticker, "sent.sticker"], poll: [Vote, "graph.what.poll"],
};

/** What it shows, or while that is not known what kind of thing it is. */
export const sentName = ({ kind, description }: SentWith): string => description ?? t(KINDS[kind][1]);

export function Sent({ things }: { things: readonly SentWith[] }) {
  return things.map((thing, i) => {
    const Icon = KINDS[thing.kind][0];
    return <span key={i} className="came"><Icon className="i" aria-hidden="true" /><span className="cutoff">{sentName(thing)}</span></span>;
  });
}
