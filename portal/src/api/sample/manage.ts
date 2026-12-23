// The sample's unit as somebody who looks after it reads and changes it.
import type { Action, Change, Holder, Place, RoomSettings, Statement } from "../managed";
import type { Done, ManageOp, Managed, Person, Read } from "../proposed";
import { now as clockNow } from "../../now";
import { demo } from "../demo";
import { ago, nothing, ok, page, people, rooms } from "./common";
import { announce } from "./state";

const { you, theo, mei, ravi } = people;
const someone = (name: string): Person => ({ id: `person-${name.toLowerCase()}`, name });
const [ada, bo, jonas, lin, tobias] = ["Ada", "Bo", "Jonas", "Lin", "Tobias"].map(someone) as [Person, Person, Person, Person, Person];

const UNIT = "place-friends", CRAG = "place-crag", KYOTO = "room-kyoto";
const place = (p: Partial<Place> & Pick<Place, "id" | "kind" | "name">): Place =>
  ({ parent: UNIT, actions: ["delegate", "manage_grants", "manage_members"], origin: "declared", retired: false, platform: null, primary: null, listing: null, settings: null, ...p });
const does = (tools: string[], more: Partial<RoomSettings> = {}): RoomSettings => ({ ambient: true, tools, purpose: null, location_disclosure: false, home_room: false, proactive: false, voice: false, ...more });
const channel = (name: string, more: Partial<Place> = {}): Place =>
  place({ id: `room-crag-${name}`, kind: "room", name, parent: CRAG, platform: "discord", origin: "discovered", settings: does(["Weather", "Places"], { ambient: name === "general", voice: name === "general" }), ...more });
const places: Place[] = [
  place({ id: UNIT, kind: "unit", name: "Friends", parent: null, primary: true }),
  place({ id: rooms.hikers.id, kind: "room", name: rooms.hikers.name, platform: "signal", settings: does(["Weather", "Places", "Transport", "Music"], { purpose: "Walks, weather and who brings what.", location_disclosure: true, home_room: true, proactive: true }) }),
  place({ id: rooms.flat.id, kind: "room", name: rooms.flat.name, platform: "whatsapp", settings: does(["Places", "Transport"], { location_disclosure: true }) }),
  place({ id: CRAG, kind: "space", name: "Crag club", platform: "discord", listing: "complete" }),
  channel("general"), channel("topos"), channel("lifts"), channel("summer-trip", { retired: true }),
  place({ id: KYOTO, kind: "room", name: "Kyoto in March", platform: "telegram", settings: does(["Places"], { ambient: false }) }),
];

const TALK: Action[] = ["view", "speak"], AUTHORED: Statement["sources"][number] = { kind: "authored", resource: null };
const state = (subject: Person | "anyone", actions: Action[], at: string, days: number, { effect = "allow", sources = [AUTHORED], in_force = true }: Partial<Statement> = {}): Statement[] =>
  actions.map((action) => ({ subject, resource: at, action, effect, sources, since: ago(24 * days), in_force, revision: "sample" }));
const list = (resource: string): Partial<Statement> => ({ sources: [{ kind: "member_list", resource }] }), deny: Partial<Statement> = { effect: "deny" };

let statements: Statement[] = [
  ...state(you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, 96),
  ...state(theo, [...TALK, "direct", "manage_members"], UNIT, 90),
  ...state(mei, TALK, rooms.hikers.id, 61, list(rooms.hikers.id)), ...state(mei, ["direct"], UNIT, 61), ...state(mei, TALK, CRAG, 40), ...state(mei, TALK, KYOTO, 11),
  ...state(ravi, TALK, rooms.hikers.id, 58, list(rooms.hikers.id)), ...state(ravi, ["direct"], UNIT, 58), ...state(ravi, TALK, "room-crag-lifts", 9),
  ...state(ada, ["view"], CRAG, 21), ...state(ada, TALK, "room-crag-topos", 20),
  ...state(jonas, TALK, "room-crag-lifts", 9),
  ...state(lin, TALK, rooms.flat.id, 44, list(rooms.flat.id)),
  ...state(tobias, TALK, CRAG, 33), ...state(tobias, TALK, "room-crag-general", 6, deny),
  ...state(bo, TALK, rooms.flat.id, 30, list(rooms.flat.id)), ...state(bo, [...TALK, "direct"], UNIT, 2, deny),
  ...state("anyone", ["speak"], "room-crag-general", 33),
];

/** What was given and taken back so far, oldest first. Of the first of it nobody wrote down who did it. */
const did = (kind: Change["kind"], subject: Person, actions: Action[], resource: string, days: number, by: Person | null, more: Partial<Change> = {}): Change[] =>
  actions.map((action) => ({ kind, subject, resource, action, effect: "allow", source: AUTHORED, changed_at: ago(24 * days), changed_by: by, ...more }));
let changed: Change[] = [
  ...did("given", you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, 96, null), ...did("given", theo, [...TALK, "direct", "manage_members"], UNIT, 90, null),
  ...did("given", lin, TALK, rooms.flat.id, 44, null, { source: { kind: "member_list", resource: rooms.flat.id } }),
  ...did("given", mei, TALK, rooms.hikers.id, 61, null, { source: { kind: "member_list", resource: rooms.hikers.id } }), ...did("given", mei, ["direct"], UNIT, 61, null),
  ...did("given", mei, TALK, CRAG, 40, theo), ...did("given", mei, ["manage_members"], UNIT, 38, you), ...did("taken_back", mei, ["manage_members"], UNIT, 24, you),
  ...did("given", mei, TALK, KYOTO, 11, you), ...did("given", mei, TALK, rooms.flat.id, 8, theo), ...did("taken_back", mei, TALK, rooms.flat.id, 5, theo),
  ...did("given", bo, TALK, rooms.flat.id, 30, null, { source: { kind: "member_list", resource: rooms.flat.id } }), ...did("given", bo, [...TALK, "direct"], UNIT, 2, theo, { effect: "deny" }),
  ...did("given", tobias, TALK, CRAG, 33, theo), ...did("given", tobias, TALK, "room-crag-general", 6, you, { effect: "deny" }),
  ...did("given", jonas, TALK, "room-crag-lifts", 9, theo), ...did("given", ravi, TALK, "room-crag-lifts", 9, theo), ...did("given", ada, ["view"], CRAG, 21, theo), ...did("given", ada, TALK, "room-crag-topos", 20, you),
];

const known: Managed[] = ([
  [you, ["signal", "discord"]], [theo, ["signal", "whatsapp", "discord"]], [mei, ["signal", "discord", "telegram"]], [ravi, ["signal", "discord"]],
  [ada, ["discord"]], [jonas, ["discord"]], [lin, ["whatsapp"]], [tobias, ["discord"]], [bo, ["whatsapp"]],
] as [Person, string[]][]).map(([person, on]) => ({ person, suspended: false, ready: [you, theo, mei].includes(person), accounts: on.map((platform) => ({ platform, label: person.name })) }));

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
const read = <T>(payload: T): Read<T> => ({ outcome: "ok", when: clockNow().toISOString(), payload });
/** How long one proof is good for, and how long a statement is written before it is in force, in ms. */
const GOOD = 5 * 60_000, SETTLES = 1_400;
let provenAt = -Infinity;

const subject = (s: Statement) => (s.subject === "anyone" ? s.subject : s.subject.id);

/** Whether anything on a place or around it allows this, for them or for anyone, and nothing there denies it. */
function allowed(who: string, action: Action, at: string): boolean {
  const around = (id: string): string[] => { const up = places.find((p) => p.id === id)?.parent; return up ? [id, ...around(up)] : [id]; };
  const all = statements.filter((s) => s.action === action && around(at).includes(s.resource) && ["anyone", who].includes(subject(s)));
  return all.length > 0 && all.every((s) => s.effect === "allow");
}

function apply(op: ManageOp): Done {
  const who = op.subject === "anyone" ? op.subject : known.find((k) => k.person.id === op.subject)?.person;
  if (!who || !places.some((p) => p.id === op.place)) return { outcome: "rejected" };
  const effect = op.kind.endsWith("allow") ? "allow" : "deny";
  const is = (s: Statement) => subject(s) === op.subject && s.resource === op.place && s.effect === effect && op.actions.includes(s.action);
  if (op.subject === you.id && op.kind === "allow" && op.actions.some((a) => !TALK.includes(a) && a !== "direct")) return { outcome: "denied", reason: "own_management" };
  if (who !== "anyone") changed = [...changed, ...did(op.kind.startsWith("retract") ? "taken_back" : "given", who, op.actions, op.place, 0, you, { effect })];
  // Only what somebody gave can be taken back; a member list keeps its own hold.
  statements = statements.flatMap((s) => {
    const sources = is(s) ? s.sources.filter((from) => from.kind !== "authored") : s.sources;
    return sources.length ? [{ ...s, sources }] : [];
  });
  if (op.kind.startsWith("retract")) return { outcome: "complete", still: op.actions.filter((a) => allowed(op.subject, a, op.place)) };
  const held = statements.filter(is).map((s) => s.action), fresh = state(who, op.actions.filter((a) => !held.includes(a)), op.place, 0, { effect, in_force: false });
  statements = [...statements.map((s) => (is(s) ? { ...s, sources: [...s.sources, AUTHORED] } : s)), ...fresh];
  void pause(SETTLES).then(() => {
    statements = statements.map((s) => (fresh.includes(s) ? { ...s, in_force: true } : s));
    announce("manage");
  });
  return { outcome: "complete" };
}

/** What stands, whoever asks. */
export const standing = {
  places: () => places,
  on: (resource: string) => statements.filter((s) => s.resource === resource),
};
/** What the one who asks may read of it, as docs/design/identity/access.md has it. */
function shown(at: string): Statement[] {
  const place = standing.places().find((p) => p.id === at), holds = (...any: Place["actions"]) => !!place?.actions.some((a) => any.includes(a));
  return standing.on(at).filter(({ action }) => (action === "speak" || action === "view" ? holds("manage_grants", "delegate") : action === "direct" ? holds("manage_grants") && (place!.primary || place!.kind === "workspace") : holds("delegate")));
}

export function resourceList() {
  const all = demo.manages.get() ? standing.places() : [];
  return all.length ? ok(page(all, "id")) : nothing();
}
/** What stands on a place, which may be nothing; of one that is not theirs to read, nothing is found. */
export function statementList(resource: string) {
  return standing.places().some((p) => p.id === resource && p.actions.some((a) => a !== "manage_members")) ? ok(page(shown(resource).map(({ resource: _, ...s }) => s), "subject,action,effect")) : nothing();
}
/** Those who hold something within a place, anyone first and then by name, some at a time. Null where the one to go on from holds nothing any more. */
export function holderList(within: string, { named = "", action = [], cursor, limit }: { named?: string; action?: string[]; cursor: string | null; limit: number }) {
  const below = (id: string): string[] => [id, ...standing.places().filter((p) => p.parent === id).flatMap((p) => below(p.id))];
  const all = new Map<string, Holder>(), name = ({ subject }: Holder) => (subject === "anyone" ? "" : (subject.name ?? "\uffff").toLowerCase());
  for (const { subject, ...rest } of below(within).flatMap(shown)) {
    if (action.length && !action.includes(rest.action)) continue;
    const id = subject === "anyone" ? subject : subject.id;
    if (!all.has(id)) all.set(id, { subject, statements: [] });
    all.get(id)!.statements.push(rest);
  }
  const found = [...all].filter(([, h]) => !named || (h.subject !== "anyone" && name(h).includes(named.toLowerCase()))).sort(([a, x], [b, y]) => (name(x) < name(y) ? -1 : name(x) > name(y) ? 1 : a < b ? -1 : 1));
  const at = found.findIndex(([id]) => id === cursor), from = at + 1, some = found.slice(from, from + limit);
  if (cursor !== null && at < 0) return null;
  if (!found.length) return nothing();
  return ok({ ...page(some.map(([, h]) => h), "anyone,name,id"), next_cursor: from + limit < found.length ? some.at(-1)![0] : null });
}

export const sampleManage = {
  /** Who is in reach within one place that the one who asks manages. */
  async managedPeople(within: string): Promise<Read<Managed[]>> {
    return read(places.some((p) => p.id === within) ? known : []);
  },
  /** What was given to somebody and taken back within one place, newest first. */
  async managedChanges(within: string, person: string): Promise<Read<Change[]>> {
    const reach = [within, ...places.filter((p) => p.parent === within).flatMap((p) => [p.id, ...places.filter((r) => r.parent === p.id).map((r) => r.id)])];
    return read(changed.filter((c) => c.subject !== "anyone" && c.subject.id === person && reach.includes(c.resource)).reverse());
  },
  /** One management operation. The same id again is the same operation. */
  async manage(_id: string, op: ManageOp): Promise<Done> {
    await pause(260);
    if (Date.now() - provenAt > GOOD) return { outcome: "denied", reason: "needs_proof" };
    const done = apply(op);
    if (done.outcome === "complete") announce("manage");
    return done;
  },
  /** Proves again who is there, with a passkey. */
  async prove(): Promise<Done> {
    await pause(700);
    provenAt = Date.now();
    return { outcome: "complete" };
  },
};
