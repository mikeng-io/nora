// The sample's unit as somebody who looks after it reads and changes it.
import type { Schemas } from "../client";
import type { Action, Change, Holder, Place, RoomSettings, Statement } from "../managed";
import type { Done, ManageOp } from "../proposed";
import { demo } from "../demo";
import { ago, nothing, ok, page, people, rooms } from "./common";
import { announce } from "./state";

const { you, theo, mei, ravi } = people;
type Person = Schemas["PersonRef"];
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

/** What was given and taken back so far, oldest first. Nobody wrote down who did it. */
const did = (kind: Change["kind"], subject: Person | "anyone", actions: Action[], resource: string, days: number, more: Partial<Change> = {}): Change[] =>
  actions.map((action) => ({ kind, subject, resource, action, effect: "allow", source: AUTHORED, changed_at: ago(24 * days), changed_by: null, ...more }));
let changed: Change[] = [
  ...did("given", you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, 96), ...did("given", theo, [...TALK, "direct", "manage_members"], UNIT, 90),
  ...did("given", lin, TALK, rooms.flat.id, 44, { source: { kind: "member_list", resource: rooms.flat.id } }),
  ...did("given", mei, TALK, rooms.hikers.id, 61, { source: { kind: "member_list", resource: rooms.hikers.id } }), ...did("given", mei, ["direct"], UNIT, 61),
  ...did("given", mei, TALK, CRAG, 40), ...did("given", mei, ["manage_members"], UNIT, 38), ...did("taken_back", mei, ["manage_members"], UNIT, 24),
  ...did("given", mei, TALK, KYOTO, 11), ...did("given", mei, TALK, rooms.flat.id, 8), ...did("taken_back", mei, TALK, rooms.flat.id, 5),
  ...did("given", bo, TALK, rooms.flat.id, 30, { source: { kind: "member_list", resource: rooms.flat.id } }), ...did("given", bo, [...TALK, "direct"], UNIT, 2, { effect: "deny" }),
  ...did("given", tobias, TALK, CRAG, 33), ...did("given", tobias, TALK, "room-crag-general", 6, { effect: "deny" }),
  ...did("given", jonas, TALK, "room-crag-lifts", 9), ...did("given", ravi, TALK, "room-crag-lifts", 9), ...did("given", ada, ["view"], CRAG, 21), ...did("given", ada, TALK, "room-crag-topos", 20),
  ...did("given", "anyone", ["speak"], "room-crag-general", 33),
];

const on = (platform: string, label: string | null = null, phone_ends: string | null = null) => ({ platform, label, phone_ends });
/** Everybody Nora knows in the unit. The last has no name yet and is suspended. */
const known: Schemas["PersonItem"][] = ([
  [you, on("discord", "ines on the wall"), on("signal", "Ines")], [theo, on("discord", "theo_k"), on("signal", "Theo K."), on("whatsapp", null, "4127")],
  [mei, on("discord", "mei climbs"), on("signal", "Mei"), on("telegram")], [ravi, on("discord", "ravi"), on("signal", null, "0386")],
  [ada, on("discord", "ada.l")], [jonas, on("discord", "jonas")], [lin, on("whatsapp", null, "7750")], [tobias, on("discord", "Tobi")], [bo, on("whatsapp", "Bo")],
  [{ id: "person-new", name: null }, on("discord")],
] as [Person, ...Schemas["PersonAccountItem"][]][]).map(([person, ...accounts]) => ({ ...person, suspended: person.name === null, ready: [you, theo, mei].some((p) => p.id === person.id), accounts }));

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
/** How long one proof is good for, and how long a statement is written before it is in force, in ms. */
const GOOD = 5 * 60_000, SETTLES = 1_400;
let provenAt = -Infinity;

const subject = (s: Statement) => idOf(s.subject);

/** Whether anything on a place or around it allows this, for them or for anyone, and nothing there denies it. */
function allowed(who: string, action: Action, at: string): boolean {
  const around = (id: string): string[] => { const up = places.find((p) => p.id === id)?.parent; return up ? [id, ...around(up)] : [id]; };
  const all = statements.filter((s) => s.action === action && around(at).includes(s.resource) && ["anyone", who].includes(subject(s)));
  return all.length > 0 && all.every((s) => s.effect === "allow");
}

function apply(op: ManageOp): Done {
  const who = op.subject === "anyone" ? op.subject : known.find((k) => k.id === op.subject);
  if (!who || !places.some((p) => p.id === op.place)) return { outcome: "rejected" };
  const effect = op.kind.endsWith("allow") ? "allow" : "deny";
  const is = (s: Statement) => subject(s) === op.subject && s.resource === op.place && s.effect === effect && op.actions.includes(s.action);
  if (op.subject === you.id && op.kind === "allow" && op.actions.some((a) => !TALK.includes(a) && a !== "direct")) return { outcome: "denied", reason: "own_management" };
  changed = [...changed, ...did(op.kind.startsWith("retract") ? "taken_back" : "given", who, op.actions, op.place, 0, { effect })];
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

/** What stands and who is there, whoever asks. */
export const standing = {
  people: (_within: string) => known,
  places: () => places,
  on: (resource: string) => statements.filter((s) => s.resource === resource),
};
/** Whether the one who asks may read what stands of an action on a place, and what changed of it, as docs/design/identity/access.md has it. */
function tells(place: Place | undefined, action: Action) {
  const holds = (...any: Place["actions"]) => !!place?.actions.some((a) => any.includes(a));
  if (action === "speak" || action === "view") return holds("manage_grants", "delegate");
  return action === "direct" ? holds("manage_grants") && !!(place?.primary || place?.kind === "workspace") : holds("delegate");
}
function shown(at: string): Statement[] {
  const place = standing.places().find((p) => p.id === at);
  return standing.on(at).filter(({ action }) => tells(place, action));
}
const below = (id: string): string[] => [id, ...standing.places().filter((p) => p.parent === id).flatMap((p) => below(p.id))];

type Asked = { cursor: string | null; limit: number };
/** One page of a list, or null where the one to go on from is not in it any more. */
function some<T>(all: T[], id: (item: T) => string, { cursor, limit }: Asked, order: string) {
  const at = all.findIndex((item) => id(item) === cursor), from = at + 1, now = all.slice(from, from + limit);
  if (cursor !== null && at < 0) return null;
  return all.length ? ok({ ...page(now, order), next_cursor: from + limit < all.length ? id(now.at(-1)!) : null }) : nothing();
}
type Ref = Schemas["PersonRef"] | "anyone";
const idOf = (who: Ref) => (who === "anyone" ? who : who.id), sorts = (who: Ref) => (who === "anyone" ? "" : (who.name ?? "\uffff").toLowerCase());
/** Those with some letters in their name, anyone first, then by name, and whoever has none last. */
const byName = <T>(all: T[], who: (item: T) => Ref, named: string) => all.filter((item) => !named || (who(item) !== "anyone" && sorts(who(item)).includes(named.toLowerCase())))
  .sort((x, y) => { const [a, b] = [who(x), who(y)], [m, n] = [sorts(a), sorts(b)]; return m < n ? -1 : m > n ? 1 : idOf(a) < idOf(b) ? -1 : 1; });

export function resourceList() {
  const all = demo.manages.get() ? standing.places() : [];
  return all.length ? ok(page(all, "id")) : nothing();
}
/** What stands on a place, which may be nothing; of one that is not theirs to read, nothing is found. */
export function statementList(resource: string) {
  return standing.places().some((p) => p.id === resource && p.actions.some((a) => a !== "manage_members")) ? ok(page(shown(resource).map(({ resource: _, ...s }) => s), "subject,action,effect")) : nothing();
}
/** Those who hold something within a place, some at a time. */
export function holderList(within: string, { named = "", action = [], ...asked }: Asked & { named?: string; action?: string[] }) {
  const all = new Map<string, Holder>();
  for (const { subject, ...rest } of below(within).flatMap(shown)) {
    if (action.length && !action.includes(rest.action)) continue;
    if (!all.has(idOf(subject))) all.set(idOf(subject), { subject, statements: [] });
    all.get(idOf(subject))!.statements.push(rest);
  }
  return some(byName([...all.values()], (h) => h.subject, named), (h) => idOf(h.subject), asked, "anyone,name,id");
}
/** Everybody Nora knows within a place, some at a time. Whether somebody has a proof is told to whoever may choose who looks after it, and to each of themselves. */
export function peopleList(within: string, { named = "", ...asked }: Asked & { named?: string }) {
  if (!standing.places().some((p) => p.id === within)) return nothing();
  const proofs = standing.places().some((p) => below(within).includes(p.id) && p.actions.includes("delegate"));
  return some(byName(standing.people(within).map((p) => ({ ...p, ready: proofs || p.id === you.id ? p.ready : null })), (p) => p, named), (p) => p.id, asked, "name,id");
}
/** What was given to somebody and taken back within a place, newest first. */
export function changeList(within: string, { person, ...asked }: Asked & { person: string }) {
  const reach = standing.places().filter((p) => below(within).includes(p.id));
  const all = changed.map((c, i) => ({ c, i })).filter(({ c }) => idOf(c.subject) === person && reach.some((p) => p.id === c.resource && tells(p, c.action))).reverse();
  const found = some(all, ({ i }) => String(i), asked, "changed_at desc");
  return found?.payload ? { ...found, payload: { ...found.payload, items: (found.payload.items as typeof all).map(({ c }) => c) } } : found;
}

export const sampleManage = {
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
