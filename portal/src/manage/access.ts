import { managesRooms, type Action, type Place, type Statement } from "../api/managed";

/** What stands for somebody, as one thing. To talk and to see are two statements, so one may stand or be denied without the other: `mute` and `blind` are a deny of one alone. */
export type Given = "talk" | "speak" | "look" | "mute" | "blind" | "none" | "shut";
export type Choice = "none" | "look" | "talk" | "shut";
export type Who = string | "anyone";
const TALK = ["view", "speak"] as const;
/** What each choice allows. */
export const ALLOWS: Record<Choice, readonly Action[]> = { none: [], look: ["view"], talk: TALK, shut: [] };

/** The statements about somebody on one place itself. */
export type Stands = (who: Who, place: string) => Statement[];
export function reader(statements: Statement[]): Stands {
  const all = new Map<string, Statement[]>();
  for (const s of statements) {
    const key = `${s.resource} ${s.subject === "anyone" ? s.subject : s.subject.id}`, own = all.get(key);
    if (own) own.push(s);
    else all.set(key, [s]);
  }
  return (who, place) => all.get(`${place} ${who}`) ?? [];
}

export const states = (own: Statement[], action: Action, effect: Statement["effect"] = "allow") => own.find((s) => s.action === action && s.effect === effect);
/** Which of talking and seeing are denied. */
export const denied = (own: Statement[]) => TALK.filter((action) => states(own, action, "deny"));
export const allows = (g: Given) => g === "talk" || g === "speak" || g === "look";

/** What of these is not in force yet: talking or looking alone where the other of the two is, and else all that stands. */
export function pending(own: Statement[]): "speak" | "view" | "all" | null {
  const waits = own.filter((s) => !s.in_force);
  if (!waits.length) return null;
  const one = TALK.find((a) => waits.every((s) => s.action === a));
  return one && own.some((s) => s.in_force && s.action !== one && TALK.some((a) => a === s.action)) ? one : "all";
}

/** What these statements come to, whether they stand on one place or on several around it. Here as everywhere a deny wins. */
export function given(own: Statement[]): Given {
  const [see, talk] = TALK.map((action) => (states(own, action, "deny") ? "deny" : states(own, action) ? "allow" : null));
  if (talk === "allow") return see === "allow" ? "talk" : "speak";
  if (see === "allow") return "look";
  if (see && talk) return "shut";
  return talk ? "mute" : see ? "blind" : "none";
}

/** What one action is to be on a place: allowed, denied, neither, or only denied no more. */
type Want = "allow" | "deny" | "unset" | "lift";
const listed = (own: Statement[], action: Action) => !!states(own, action)?.sources.some((from) => from.kind === "member_list");

/** One statement that is written or taken back, as one operation of Nora's. */
export type ManageOp = { kind: "allow" | "deny" | "retract_allow" | "retract_deny"; subject: Who; actions: Action[]; place: string };
/** What the one who asks saw stand for somebody on a place, by Nora's own name for it. She refuses a change that names another, for somebody else was first. */
export const seen = (own: Statement[]) => own[0]?.revision ?? "nothing";

/** What it takes to make this so on one place. What a member list holds cannot be taken back, so only a deny ends it: `blocks` are the actions denied for that alone. Denies come first and are lifted last, so nothing is allowed on the way that was not before and will not be after. */
export function toMake(own: Statement[], subject: Who, place: string, wants: [Action, Want][]): { ops: ManageOp[]; blocks: Action[] } {
  const does: Record<ManageOp["kind"], Action[]> = { deny: [], retract_allow: [], allow: [], retract_deny: [] }, blocks: Action[] = [];
  for (const [action, want] of wants) {
    const allow = states(own, action), deny = states(own, action, "deny"), stays = want === "unset" && listed(own, action);
    if (want === "deny" || stays) {
      if (!deny) does.deny.push(action);
      if (!deny && stays) blocks.push(action);
    } else if (deny) does.retract_deny.push(action);
    if (want === "unset" && allow?.sources.some((from) => from.kind === "authored")) does.retract_allow.push(action);
    if (want === "allow" && !allow) does.allow.push(action);
  }
  return { ops: (Object.keys(does) as ManageOp["kind"][]).filter((kind) => does[kind].length).map((kind) => ({ kind, subject, actions: does[kind], place })), blocks };
}

/** The same for talking and seeing together. */
export function toChoose(own: Statement[], who: Who, { id, primary }: Pick<Place, "id" | "primary">, choice: Choice) {
  // To let somebody look and no more keeps a deny of talking, for something around the place may allow that.
  const wants: [Action, Want][] = TALK.map((action) => [action, choice === "shut" || (choice === "look" && action === "speak" && states(own, action, "deny")) ? "deny" : ALLOWS[choice].includes(action) ? "allow" : "unset"]);
  // Shut out of the unit where private messages are allowed, somebody has none of those either. Talk and Not set give them back, and Look does not.
  const back = given(own) === "shut" && choice !== "look" && !TALK.every((action) => !ALLOWS[choice].includes(action) && listed(own, action));
  if (primary && (choice === "shut" || back)) wants.push(["direct", choice === "shut" ? "deny" : "lift"]);
  return toMake(own, who, id, wants);
}

/** The places below one in the order of the tree, each with how deep it lies. */
export function inTree(places: Place[], parent: string | null = null, depth = 0): { place: Place; depth: number }[] {
  return places.filter((p) => p.parent === parent).flatMap((place) => [{ place, depth }, ...inTree(places, place.id, depth + 1)]);
}
/** What a place is in, nearest first, as far as the one who asks manages it. */
export function above(places: Place[], place: Place): Place[] {
  const next = places.find((p) => p.id === place.parent);
  return next ? [next, ...above(places, next)] : [];
}

/** What was given and denied of talking and seeing on a place itself, without what is given to no effect because it is denied for all around. */
export function effective(stands: Stands, who: Who, places: Place[], place: Place): { all: Statement[]; own: Statement[] } {
  const all = stands(who, place.id).filter((s) => s.action === "speak" || s.action === "view"), cut = denied(above(places, place).flatMap((by) => stands(who, by.id)).filter((s) => s.in_force));
  return { all, own: all.filter((s) => s.effect === "deny" || !cut.some((action) => action === s.action)) };
}

/** The management action over groups, servers and rooms, which the contract does not name yet. */
const ROOMS = "manage_rooms" as Action;
/** The two that stand on the instance and on nothing else. */
const OF_INSTANCE = ["manage_settings", "manage_credentials"] as const satisfies readonly Action[];
/** What can be given to somebody to look after a place by. All but the two of the instance reach into whatever is in it. `rooms`: whether this Nora knows the one over rooms. */
export const keepsOn = ({ kind }: Pick<Place, "kind">, rooms: boolean): Action[] => ["manage_members", "manage_grants", ...(rooms ? [ROOMS] : []), ...(kind === "instance" ? OF_INSTANCE : []), "delegate"];
/** Whether Nora knows the action over rooms: she names it wherever the one who asks holds it. */
export const knowsRooms = (places: Place[]) => places.some(managesRooms);
/** Whether the one who asks holds all of them on the instance. */
export const holdsEverything = (places: Place[]) => { const top = places.find((p) => p.kind === "instance"); return !!top && keepsOn(top, knowsRooms(places)).every((action) => (top.actions as Action[]).includes(action)); };
const holds = (all: Statement[], action: Action) => !!states(all, action) && !states(all, action, "deny");
/** Whether somebody was given to look after a place, there or for all of what it is in. */
export function looksAfter(stands: Stands, who: Who, places: Place[], place: Place) {
  const own = stands(who, place.id), all = [...own, ...above(places, place).flatMap((p) => stands(who, p.id))];
  return keepsOn({ kind: "unit" }, true).some((action) => holds(all, action)) || (place.kind === "instance" && OF_INSTANCE.some((action) => holds(own, action)));
}
