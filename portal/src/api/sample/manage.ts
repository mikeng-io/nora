// The sample's unit as somebody who looks after it reads and changes it. Here the sample decides
// what Nora would: from statements, each allowing or denying something in a place and all below it.
import type { Access, Action, Change, ManageOp, Managed, Member, Person, Place, Read, Reason, SeenAccount, Verdict } from "../proposed";
import { now as clockNow } from "../../now";
import { ago, people, rooms } from "./common";
import { announce } from "./state";

const { you, theo, mei, ravi } = people;
const someone = (name: string): Person => ({ id: `person-${name.toLowerCase()}`, name });
const [ada, bo, jonas, lin, tobias] = ["Ada", "Bo", "Jonas", "Lin", "Tobias"].map(someone) as [Person, Person, Person, Person, Person];

const UNIT = "place-friends", CRAG = "place-crag";
const place = (p: Partial<Place> & Pick<Place, "id" | "kind" | "name">): Place => ({ parent: UNIT, platform: null, yours: [], primary: false, room: null, ...p });
const channel = (name: string, members: number): Place => place({
  id: `room-crag-${name}`, kind: "room", name, parent: CRAG, platform: "discord",
  room: { from: "found", by: null, at: null, members, hears: name === "general" ? "all" : "addressed", tools: ["Weather", "Places"], tells_where: false },
});
let places: Place[] = [
  place({ id: UNIT, kind: "unit", name: "Friends", parent: null, primary: true }),
  place({ id: rooms.hikers.id, kind: "room", name: rooms.hikers.name, platform: "signal", room: { from: "file", by: null, at: null, members: 4, hears: "all", tools: ["Weather", "Places", "Transport", "Music"], tells_where: true } }),
  place({ id: rooms.flat.id, kind: "room", name: rooms.flat.name, platform: "whatsapp", room: { from: "file", by: null, at: null, members: 4, hears: "all", tools: ["Places", "Transport"], tells_where: true } }),
  place({ id: CRAG, kind: "space", name: "Crag club", platform: "discord" }),
  channel("general", 38), channel("topos", 38), channel("lifts", 12),
  place({ id: "room-kyoto", kind: "room", name: "Kyoto in March", platform: "telegram", room: { from: "room", by: theo, at: ago(24 * 11), members: null, hears: "addressed", tools: ["Places"], tells_where: false } }),
];

type Statement = { who: string | "anyone"; effect: "allow" | "deny"; action: Action; place: string; source: Reason["source"] };
const gave = (by: Person | null, days: number): Reason["source"] => ({ kind: "given", by, at: ago(24 * days) });
const TALK: Action[] = ["view", "speak"];
const state = (who: Person | "anyone", actions: Action[], at: string, source: Reason["source"], effect: Statement["effect"] = "allow"): Statement[] =>
  actions.map((action) => ({ who: who === "anyone" ? who : who.id, effect, action, place: at, source }));
const list = (room: string): Reason["source"] => ({ kind: "list", room });

let statements: Statement[] = [
  ...state(you, [...TALK, "direct", "manage_members", "manage_grants", "delegate"], UNIT, gave(null, 96)),
  ...state(theo, [...TALK, "direct", "manage_members"], UNIT, gave(you, 90)),
  ...state(mei, TALK, rooms.hikers.id, list(rooms.hikers.id)),
  ...state(mei, ["direct"], UNIT, gave(you, 61)),
  ...state(mei, TALK, CRAG, gave(theo, 40)),
  ...state(mei, TALK, "room-kyoto", gave(theo, 11)),
  ...state(ravi, TALK, rooms.hikers.id, list(rooms.hikers.id)),
  ...state(ravi, ["direct"], UNIT, gave(you, 58)),
  ...state(ravi, TALK, "room-crag-lifts", gave(theo, 9)),
  ...state(ada, ["view"], CRAG, gave(theo, 21)),
  ...state(ada, ["speak"], "room-crag-topos", gave(you, 20)),
  ...state(jonas, TALK, "room-crag-lifts", gave(theo, 9)),
  ...state(lin, TALK, rooms.flat.id, list(rooms.flat.id)),
  ...state(tobias, TALK, CRAG, gave(theo, 33)),
  ...state(tobias, TALK, "room-crag-general", gave(you, 6), "deny"),
  ...state(bo, TALK, rooms.flat.id, list(rooms.flat.id)),
  ...state(bo, [...TALK, "direct"], UNIT, gave(you, 2), "deny"),
  ...state("anyone", ["speak"], "room-crag-general", gave(theo, 33)),
];

const ACCOUNTS: Record<string, Member["accounts"]> = {
  [you.id]: [{ platform: "signal", label: "Number ending 4821" }, { platform: "discord", label: "ines.k" }],
  [theo.id]: [{ platform: "signal", label: "Theo" }, { platform: "whatsapp", label: "Theo" }, { platform: "discord", label: "theo_up" }],
  [mei.id]: [{ platform: "signal", label: "Mei" }, { platform: "discord", label: "meiprints" }, { platform: "telegram", label: "mei" }],
  [ravi.id]: [{ platform: "signal", label: "Ravi" }, { platform: "discord", label: "ravi.exe" }],
  [ada.id]: [{ platform: "discord", label: "ada.lines" }],
  [jonas.id]: [{ platform: "discord", label: "jonas" }],
  [lin.id]: [{ platform: "whatsapp", label: "Lin" }],
  [tobias.id]: [{ platform: "discord", label: "tobi.climbs" }],
  [bo.id]: [{ platform: "whatsapp", label: "Bo" }],
};
let known: Person[] = [you, theo, ada, bo, jonas, lin, mei, ravi, tobias];
let seen: SeenAccount[] = [
  { id: "account-pocketjam", platform: "discord", label: "pocketjam", room: "room-crag-lifts", since: ago(24 * 3) },
  { id: "account-nadia", platform: "telegram", label: "Nadia", room: "room-kyoto", since: ago(24 * 1.5) },
  { id: "account-crimpy", platform: "discord", label: "crimpy", room: "room-crag-topos", since: ago(20) },
];

let made = 1;
const change = (c: Omit<Change, "id" | "from" | "outcome" | "person" | "actions" | "place" | "name"> & Partial<Change>): Change =>
  ({ id: `change-${made++}`, from: "portal", outcome: "complete", person: null, actions: [], place: null, name: null, ...c });
let changes: Change[] = [
  change({ kind: "deny", at: ago(24 * 2), by: you, person: bo, actions: [...TALK, "direct"], place: UNIT }),
  change({ kind: "deny", at: ago(24 * 6), by: you, person: tobias, actions: TALK, place: "room-crag-general" }),
  change({ kind: "allow", at: ago(24 * 9), by: theo, from: "chat", person: jonas, actions: TALK, place: "room-crag-lifts" }),
  change({ kind: "allow", at: ago(24 * 9 + 0.1), by: theo, from: "chat", person: ravi, actions: TALK, place: "room-crag-lifts" }),
  change({ kind: "register", at: ago(24 * 9 + 0.2), by: theo, from: "chat", person: jonas }),
  change({ kind: "allow", at: ago(24 * 11), by: theo, person: mei, actions: TALK, place: "room-kyoto", outcome: "incomplete" }),
  change({ kind: "register_room", at: ago(24 * 11 + 0.2), by: theo, from: "chat", place: "room-kyoto" }),
  change({ kind: "allow", at: ago(24 * 90), by: you, person: theo, actions: ["manage_members"], place: UNIT }),
  change({ kind: "allow", at: ago(24 * 96), by: null, from: "host", person: you, actions: ["manage_members", "manage_grants", "delegate"], place: UNIT }),
];

/** The place and all it is in, nearest first. */
const above = (id: string): string[] => { const at = places.find((p) => p.id === id); return at ? [id, ...(at.parent ? above(at.parent) : [])] : []; };
const ACTIONS: Action[] = ["view", "speak", "direct", "manage_members", "manage_grants", "delegate"];

function verdicts(who: string | "anyone"): Verdict[] {
  return places.flatMap((p) => ACTIONS.flatMap((action): Verdict[] => {
    if (action === "direct" && !p.primary) return [];
    const open = action === "view" || action === "speak";
    const on = above(p.id).flatMap((at) => statements.filter((s) => s.place === at && s.action === action && (s.who === who || (open && s.who === "anyone"))));
    const denied = on.filter((s) => s.effect === "deny"), counts = denied.length ? denied : on;
    if (!counts.length) return [];
    return [{ place: p.id, action, allowed: !denied.length, because: counts.map((s) => ({ effect: s.effect, place: s.place, to: s.who === "anyone" ? "anyone" : "person", source: s.source })) }];
  }));
}

const pause = (ms: number) => new Promise((r) => setTimeout(r, ms));
const read = <T>(payload: T): Read<T> => ({ outcome: "ok", when: clockNow().toISOString(), payload });
/** How long one proof is good for, in ms. */
const GOOD = 5 * 60_000;
let provenAt = -Infinity;

function apply(op: ManageOp): Managed {
  const at = clockNow().toISOString(), write = (c: Partial<Change> & Pick<Change, "kind">) => { changes = [change({ at, by: you, ...c }), ...changes]; };
  if (op.kind === "register") {
    const account = seen.find((s) => s.id === op.account), name = op.name.trim();
    if (!account || !name) return { outcome: "rejected" };
    const person = { id: `person-${account.id}`, name };
    known = [...known, person];
    ACCOUNTS[person.id] = [{ platform: account.platform, label: account.label }];
    seen = seen.filter((s) => s !== account);
    write({ kind: "register", person });
    return { outcome: "complete", subject: person.id };
  }
  if (op.kind === "rename_room" || op.kind === "remove_room") {
    const room = places.find((p) => p.id === op.place);
    if (!room?.room || (op.kind === "remove_room" && room.room.from !== "room")) return { outcome: "rejected" };
    // As on the platforms: she can rename a room only where she looks after it there too.
    if (op.kind === "rename_room" && room.platform === "whatsapp") return { outcome: "denied", reason: "platform" };
    write({ kind: op.kind, place: room.id, name: op.kind === "rename_room" ? op.name : room.name });
    places = op.kind === "remove_room" ? places.filter((p) => p !== room) : places.map((p) => (p === room ? { ...p, name: op.name } : p));
    return { outcome: "complete" };
  }
  const effect = op.kind.endsWith("allow") ? "allow" : "deny", person = op.person === "anyone" ? op.person : known.find((p) => p.id === op.person);
  if (!person || !places.some((p) => p.id === op.place)) return { outcome: "rejected" };
  const mine = (s: Statement) => s.who === op.person && s.place === op.place && s.effect === effect && op.actions.includes(s.action) && s.source.kind === "given";
  statements = statements.filter((s) => !mine(s));
  if (!op.kind.startsWith("retract")) statements = [...statements, ...state(person, op.actions, op.place, { kind: "given", by: you, at }, effect)];
  write({ kind: op.kind, person, actions: op.actions, place: op.place });
  return { outcome: "complete" };
}

export const sampleManage = {
  async places(): Promise<Read<Place[]>> {
    const held = verdicts(you.id);
    return read(places.map((p) => ({ ...p, yours: held.filter((v) => v.place === p.id && v.allowed && !["view", "speak", "direct"].includes(v.action)).map((v) => v.action) })));
  },
  async access(): Promise<Read<Access>> {
    return read({ members: known.map((person) => ({ person, accounts: ACCOUNTS[person.id] ?? [], suspended: false, verdicts: verdicts(person.id) })), anyone: verdicts("anyone") });
  },
  async seenAccounts(): Promise<Read<SeenAccount[]>> {
    return read(seen);
  },
  async changes(): Promise<Read<Change[]>> {
    return read(changes);
  },
  /** One management operation. The same id again is the same operation. */
  async manage(_id: string, op: ManageOp): Promise<Managed> {
    await pause(260);
    if (Date.now() - provenAt > GOOD) return { outcome: "denied", reason: "needs_proof" };
    const done = apply(op);
    if (done.outcome === "complete") announce("manage");
    return done;
  },
  /** Proves again who is there, with a passkey. */
  async prove(): Promise<Managed> {
    await pause(700);
    provenAt = Date.now();
    return { outcome: "complete" };
  },
};
