import { sampled } from "../api/demo";
import type { Action, ManageOp, Place, Statement } from "../api/proposed";

/** What stands for somebody on one place, as one thing. To talk and to see are two statements, so one may stand without the other. */
export type Given = "talk" | "speak" | "look" | "none" | "shut";
export type Choice = "none" | "look" | "talk" | "shut";
export type Who = string | "anyone";
const TALK: Action[] = ["view", "speak"];
const ALLOWS: Record<Choice, Action[]> = { none: [], look: ["view"], talk: TALK, shut: [] };

const isOf = (s: Statement, who: Who) => (s.subject === "anyone" ? who === "anyone" : s.subject.id === who);
/** The statements about somebody on one place itself. */
export const on = (statements: Statement[], who: Who, place: string) => statements.filter((s) => s.place === place && isOf(s, who));
export const states = (own: Statement[], action: Action, effect: Statement["effect"] = "allow") => own.find((s) => s.action === action && s.effect === effect);

/** What was given on this place, and nothing of what the places around it say. Here as everywhere a deny wins. */
export function given(own: Statement[]): Given {
  const [see, talk] = TALK.map((action) => (states(own, action, "deny") ? "deny" : states(own, action) ? "allow" : null));
  if (talk === "allow") return see === "allow" ? "talk" : "speak";
  if (see === "allow") return "look";
  return see || talk ? "shut" : "none";
}

/** What it takes to make this what stands on a place. What a member list holds cannot be taken back: `listed` says so, and then only a deny ends it. */
export function toChoose(own: Statement[], who: Who, { id: place, primary = false }: Pick<Place, "id" | "primary">, choice: Choice): { ops: ManageOp[]; listed: boolean } {
  const want = ALLOWS[choice], ops: ManageOp[] = [];
  const add = (kind: ManageOp["kind"], actions: Action[]) => { if (actions.length) ops.push({ kind, subject: who, actions, place }); };
  // Shut out of the unit where private messages are allowed, somebody has none of those either.
  const all: Action[] = primary ? [...TALK, "direct"] : TALK;
  const held = (action: Action) => states(own, action);
  if (choice === "shut") {
    // What was given stays beneath, so letting them back in brings it back.
    add("deny", all.filter((a) => !states(own, a, "deny")));
    return { ops, listed: false };
  }
  const kept = TALK.filter((a) => !want.includes(a) && held(a)?.sources.some((from) => from.kind === "member_list"));
  add("retract_deny", all.filter((a) => states(own, a, "deny") && !kept.includes(a)));
  add("allow", want.filter((a) => !held(a)));
  add("retract_allow", TALK.filter((a) => !want.includes(a) && held(a)?.sources.some((from) => from.kind === "authored")));
  add("deny", kept.filter((a) => !states(own, a, "deny")));
  return { ops, listed: kept.length > 0 };
}

/** The places in the order of the tree, each with how deep it lies. */
export function inTree(places: Place[], parent: string | null = null, depth = 0): { place: Place; depth: number }[] {
  return places.filter((p) => p.parent === parent).flatMap((place) => [{ place, depth }, ...inTree(places, place.id, depth + 1)]);
}
/** What a place is in, nearest first, as far as the one who asks manages it. */
export function above(places: Place[], place: Place): Place[] {
  const next = places.find((p) => p.id === place.parent);
  return next ? [next, ...above(places, next)] : [];
}

/** No operation of Nora's changes any of this yet, so only the sample can be changed. */
const changeable = sampled;
/** Whether the one who asks may write this there. */
export const may = (place: Place, action: Place["actions"][number]) => changeable && place.actions.includes(action);

export const LOOKS_AFTER = ["manage_members", "manage_grants", "delegate"] as const;
/** Whether somebody was given to look after a place. */
export const looksAfter = (statements: Statement[], who: Who, place: string) => { const own = on(statements, who, place); return LOOKS_AFTER.some((a) => states(own, a) && !states(own, a, "deny")); };
