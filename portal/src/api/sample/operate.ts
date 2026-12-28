// Carries out on the sample's Nora what the control panel asks for and no contract names yet (../panel.ts).
import { befalls } from "../demo";
import type { Asked } from "../panel";
import { awaitAccount, claimAccount, putAside } from "./begin";
import { ok } from "./common";
import { beginConnecting, changeConnection } from "./connections";
import { changePrice } from "./prices";
import { addRoom, addUnit, changeResource, moveResource, removeResource, restoreResource } from "./registry";
import { changeSetting } from "./settings";
import { announce } from "./state";

type Op = { id: string } & Asked;
/** What each of them does, and what comes back of it. Their names are what tells one from those the contract has. */
const DOES: { [K in Asked["kind"]]?: (op: Extract<Op, { kind: K }>) => object } = {
  set_setting: changeSetting, unset_setting: changeSetting,
  give_credential: beginConnecting, link_account: beginConnecting, sign_in_there: beginConnecting,
  accept_account: changeConnection, leave_connecting: changeConnection, pause_connection: changeConnection, resume_connection: changeConnection, disconnect: changeConnection,
  add_unit: addUnit, add_room: addRoom, add_space: addRoom, change_resource: changeResource, move_resource: moveResource, remove_resource: removeResource, restore_resource: restoreResource,
  put_aside_step: putAside, take_up_step: putAside, await_account: awaitAccount, claim_account: claimAccount,
  set_price: changePrice, unset_price: changePrice,
};
export const ofPanel = (op: { kind: string }): op is Op => op.kind in DOES;

/** How each ended, by its id: asked again it is the same one, and is not done twice. What was given is not kept. */
const ended = new Map<string, object>();
/** Those that Nora has only taken note of, with how often was asked after them. She takes some at the third time and others never. */
const noted = new Map<string, { op: Op; never: boolean; looks: number }>();
const under = (op: Op) => { const item = { id: op.id, kind: op.kind, subject: "subject" in op ? op.subject : null, outcome: "pending", reason: null }; return { ...ok(item), outcome: "pending" }; };
/** What became of one of those. */
export async function lookOperation(id: string) {
  const one = noted.get(id);
  if (!one) return null;
  if (++one.looks < 3) return ok(under(one.op).payload);
  const { payload } = one.never ? { payload: { ...under(one.op).payload, outcome: "unavailable", reason: "not_carried_out" } } : await done(one.op);
  return ok(payload);
}
export async function operate(op: Op) {
  await new Promise((go) => setTimeout(go, 240));
  const never = !("values" in op) && befalls("never");
  if (never || (!("values" in op) && befalls("slow"))) noted.set(op.id, { op, never, looks: 0 });
  return noted.has(op.id) ? under(op) : done(op);
}
async function done(op: Op) {
  // Whether a wait still lasts is told anew each time.
  const came = (op.kind !== "await_account" && ended.get(op.id)) || (DOES[op.kind] as (op: Op) => object)(op);
  // One that asks back is not over: the same is asked again by the same id.
  if (!["unconfirmed", "account_unconfirmed"].includes((came as { reason?: string }).reason ?? "")) ended.set(op.id, came);
  const { reason, outcome = reason ? "rejected" : "complete" } = came as { reason?: string | null; outcome?: string };
  if (outcome === "complete") announce("manage");
  return { ...ok({ ...("values" in op || "key" in op ? {} : { id: op.id }), kind: op.kind, subject: "subject" in op ? op.subject : null, recorded_at: new Date().toISOString(), reason: null, ...came, outcome }), outcome };
}
