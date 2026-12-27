// Carries out on the sample's Nora what the control panel asks for and no contract names yet (../panel.ts).
import type { Asked } from "../panel";
import { ok } from "./common";
import { beginConnecting, changeConnection } from "./connections";
import { changeSetting } from "./settings";
import { announce } from "./state";

type Op = { id: string } & Asked;
/** What each of them does, and what comes back of it. Their names are what tells one from those the contract has. */
const DOES: { [K in Asked["kind"]]?: (op: Extract<Op, { kind: K }>) => object } = {
  set_setting: changeSetting, unset_setting: changeSetting,
  give_credential: beginConnecting, link_account: beginConnecting, sign_in_there: beginConnecting,
  accept_account: changeConnection, leave_connecting: changeConnection, pause_connection: changeConnection, resume_connection: changeConnection, disconnect: changeConnection,
};
export const ofPanel = (op: { kind: string }): op is Op => op.kind in DOES;

/** How each ended, by its id: asked again it is the same one, and is not done twice. What was given is not kept. */
const ended = new Map<string, object>();
export async function operate(op: Op) {
  await new Promise((go) => setTimeout(go, 240));
  const came = ended.get(op.id) ?? (DOES[op.kind] as (op: Op) => object)(op);
  ended.set(op.id, came);
  const { reason, outcome = reason ? "rejected" : "complete" } = came as { reason?: string | null; outcome?: string };
  if (outcome === "complete") announce("manage");
  return { ...ok({ ...("values" in op || "key" in op ? {} : { id: op.id }), kind: op.kind, subject: "subject" in op ? op.subject : null, recorded_at: new Date().toISOString(), reason: null, ...came, outcome }), outcome };
}
