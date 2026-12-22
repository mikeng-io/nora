import type { Access, Action, ManageOp, Member, Place, Reason, Verdict } from "../api/proposed";

/** What somebody may do with Nora in one place, as one thing. To talk and to see are two statements, so one may stand without the other. */
export type Level = "talk" | "speak" | "look" | "none" | "shut";
export type Choice = "none" | "look" | "talk";
/** What each choice allows. */
const GIVES: Record<Choice, Action[]> = { none: [], look: ["view"], talk: ["view", "speak"] };
const TALK = GIVES.talk;

export const verdict = (verdicts: Verdict[], place: string, action: Action) => verdicts.find((v) => v.place === place && v.action === action);

export function levelOf(verdicts: Verdict[], place: string): Level {
  const [view, speak] = TALK.map((action) => verdict(verdicts, place, action));
  if (speak?.allowed) return view?.allowed ? "talk" : "speak";
  if (view?.allowed) return "look";
  return [view, speak].some((v) => v?.because.some((r) => r.effect === "deny")) ? "shut" : "none";
}

/** Why it is so: what allows the most that is allowed there, or what denies it. */
export function why(verdicts: Verdict[], place: string): Reason[] {
  const [view, speak] = TALK.map((action) => verdict(verdicts, place, action));
  return (speak?.allowed ? speak : view?.allowed ? view : speak ?? view)?.because ?? [];
}

const given = (r: Reason, place: string) => r.source.kind === "given" && r.place === place && r.to === "person";

/** What it takes to bring somebody to a choice in a place. What still allows more there is `against` it: then only shutting them out there does it. */
export function toChoose(member: Member, place: string, choice: Choice): { ops: ManageOp[]; against: Reason[] } {
  const person = member.person.id, ops: ManageOp[] = [], against: Reason[] = [];
  const add: Action[] = [], back: Action[] = [], deny: Action[] = [];
  for (const action of TALK) {
    const v = verdict(member.verdicts, place, action), wanted = GIVES[choice].includes(action);
    if (wanted && !v?.allowed) add.push(action);
    if (wanted || !v?.allowed) continue;
    if (v.because.some((r) => given(r, place))) back.push(action);
    const still = v.because.filter((r) => !given(r, place));
    if (still.length) { deny.push(action); against.push(...still); }
  }
  if (add.length) ops.push({ kind: "allow", person, actions: add, place });
  if (back.length) ops.push({ kind: "retract_allow", person, actions: back, place });
  if (deny.length) ops.push({ kind: "deny", person, actions: deny, place });
  return { ops, against };
}

/** Where somebody is shut out by a statement of that very place, which can be taken back there. */
export function letBack(member: Member, place: string): ManageOp[] {
  const actions = [...TALK, "direct" as const].filter((action) => {
    const v = verdict(member.verdicts, place, action);
    return v && !v.allowed && v.because.some((r) => r.effect === "deny" && given(r, place));
  });
  return actions.length ? [{ kind: "retract_deny", person: member.person.id, actions, place }] : [];
}

/** The places in the order of the tree, each with what it is in before it. */
export function inTree(places: Place[], parent: string | null = null, depth = 0): { place: Place; depth: number }[] {
  return places.filter((p) => p.parent === parent).flatMap((place) => [{ place, depth }, ...inTree(places, place.id, depth + 1)]);
}

/** Whether the one who asks may do this there: a management action reaches what lies below, which Nora says for every place. */
export const may = (place: Place | undefined, action: Action) => !!place?.yours.includes(action);

export const LOOKS_AFTER = ["manage_members", "manage_grants", "delegate"] as const;
export const looksAfter = (m: Member, place: string) => LOOKS_AFTER.filter((action) => verdict(m.verdicts, place, action)?.allowed);

/** Who may talk with her in a room, and whether anyone may. */
export function talkers(access: Access, room: string) {
  return { people: access.members.filter((m) => ["talk", "speak"].includes(levelOf(m.verdicts, room))), anyone: verdict(access.anyone, room, "speak")?.allowed ?? false };
}
