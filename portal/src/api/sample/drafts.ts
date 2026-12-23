// Words that the sample's Nora would say in a room for the person, and what became of them.
import type { Schemas } from "../client";
import { at, people, roomRef, rooms } from "./common";
import { announce } from "./state";
import { now as clockNow } from "../../now";

type Draft = Schemas["DraftItem"];
const drafts = new Map<string, Draft>();
const stands = (id: string, to: Partial<Draft>) => { drafts.set(id, { ...drafts.get(id)!, ...to }); announce("drafts"); };

/** Only one waits for a room at a time: newer words take the place of those before them. `message` is the line that asked. */
export function propose(text: string, message: string | null) {
  for (const d of drafts.values()) if (d.state === "waiting") stands(d.id, { state: "lapsed", reason: "replaced", settled_at: clockNow().toISOString() });
  const id = `draft-${drafts.size + 1}`;
  drafts.set(id, { id, text, said_as: people.you.name, room: roomRef(rooms.hikers), platform: rooms.hikers.platform, state: "waiting", reason: null, made_at: clockNow().toISOString(), until: at(1, 14), approved_at: null, settled_at: null, message });
  announce("drafts");
}
export const draftItem = (id: string) => drafts.get(id) ?? null;
export const draftList = () => [...drafts.values()].reverse();

/** Takes the yes to exactly these words, once. They are sent a moment later. */
export function approve(id: string): Pick<Schemas["ApprovalOperationItem"], "reason" | "state"> {
  const draft = drafts.get(id);
  if (!draft) return { reason: "no_such_draft", state: null };
  if (draft.state !== "waiting") return { reason: "draft_not_waiting", state: draft.state };
  stands(id, { state: "approved", approved_at: clockNow().toISOString() });
  setTimeout(() => stands(id, { state: "sent", settled_at: clockNow().toISOString() }), 1_500);
  return { reason: null, state: "approved" };
}
