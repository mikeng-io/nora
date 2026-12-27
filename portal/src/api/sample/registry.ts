// The groups, servers and rooms of the sample's Nora as somebody who may manage rooms changes them, by the rules of feat/registry-operations.
import { befalls } from "../demo";
import { managesRooms, type Place, type RoomSettings } from "../managed";
import type { AddRoom, AddUnit, ChangeResource, Effects, MoveResource, RemoveResource, ResourceChanged, RestoreResource, Shared } from "../panel";
import { ago, people } from "./common";
import { standing } from "./manage";
import { record } from "./record";
import { announce } from "./state";

const { you } = people;
/** Another number for each change of one. */
const times = new Map<string, number>(), revisionOf = (id: string) => `p${times.get(id) ?? 0}`;
/** What Nora calls one where somebody chose that, and what a room of a server has of its own. */
const labels = new Map<string, string>(), own = new Map<string, NonNullable<Place["own"]>>();
const servers = new Map<string, NonNullable<Place["server"]>>(), CLOSED = { takes_new_channels: false, ambient: false, location_disclosure: false, tools: [] as string[] };
const serverOf = (id: string) => servers.get(id) ?? (id === "place-crag" ? { takes_new_channels: true, ambient: false, location_disclosure: false, tools: ["Weather", "Places"] } : CLOSED);
const ownOf = (p: Place) => own.get(p.id) ?? (p.id === "room-crag-general" ? ["ambient" as const] : []);
const one = (id: string | null | undefined) => standing.all.find((p) => p.id === id), unitOf = (p: Place): Place => (p.kind === "unit" ? p : unitOf(one(p.parent)!));
const inside = (id: string) => standing.all.filter((p) => p.parent === id), isServer = (p: Place | undefined) => p?.kind === "space";

/** How long one that was added here waits for its sign, in ms: somebody says it in the room, or its platform's member list shows who added it. */
const SIGN_MS = 15_000;
const added = new Map<string, number>();
/** The sign from inside: from then on she takes part there, closed as every room begins. */
export function signInside(id: string) {
  const at = one(id);
  if (!at?.waiting) return;
  delete at.waiting;
  Object.assign(at, { actions: ["delegate", "manage_grants", "manage_members", "manage_rooms"], name: at.name ?? "New room", ...(at.kind === "room" ? { settings: begins() } : { listing: "complete" }) });
  added.delete(id);
}
const begins = (from: Partial<RoomSettings> = {}): RoomSettings => ({ ambient: false, tools: [], purpose: null, location_disclosure: false, home_room: false, proactive: false, voice: false, ...from });

/** The places with what is told besides to whoever may manage rooms on them. */
export function registered(places: Place[]): Place[] {
  for (const [id, at] of added) if (Date.now() - at > SIGN_MS) signInside(id);
  return places.map((p) => {
    const { waiting: _, ...rest } = p;
    if (!managesRooms(p) || p.kind === "instance") return p;
    return { ...rest, ...(p.waiting && { waiting: p.waiting }), revision: revisionOf(p.id), ...((p.kind === "unit" || labels.has(p.id)) && { label: labels.get(p.id) ?? p.name }), ...(p.kind === "unit" && { words_inside: true }), ...(isServer(p) && { server: serverOf(p.id) }), ...(isServer(one(p.parent)) && { own: ownOf(p) }) };
  });
}

/* by the rules */

const D = "\\d{17,20}", GROUPS: Record<string, RegExp> = { discord: RegExp(`^${D}/${D}$`), signal: /^[A-Za-z0-9+/]{43}=$/, telegram: /^-\d{5,20}$/, whatsapp: /^\d[\d-]{4,40}@g\.us$/, instagram: /^\d{5,30}$/ }, SERVERS: Record<string, RegExp> = { discord: RegExp(`^${D}$`) };
type Follows = Omit<Effects, "digest">;
const NONE: Follows = { new_people: 0, others_can_join: false, gained: [], lost: [], anyone_loses: [], listed_people_lose: 0, reminders: 0, home_room: false, room_count: 0, history_stays: false };
const refuse = (reason: ResourceChanged["reason"]): ResourceChanged => (reason === "not_allowed" ? { reason, outcome: "denied" } : { reason });
const may = (p: Place | undefined) => managesRooms(standing.places().find((x) => x.id === p?.id)), mayAll = () => may(one("instance"));
const PLATFORMS = ["signal", "discord", "whatsapp", "instagram", "telegram"];
/** Whether a name is another's in the same unit. */
const taken = (name: string, at: Place, unit: Place) => (PLATFORMS.includes(name.trim().toLowerCase()) ? "names_a_network" as const : standing.all.some((p) => p.id !== at.id && !p.retired && p.kind === at.kind && (at.kind === "unit" || (p.kind !== "unit" && p.kind !== "instance" && unitOf(p).id === unit.id)) && (labels.get(p.id) ?? p.name)?.toLowerCase() === name.trim().toLowerCase()) ? "name_taken" as const : null);
const changes = (id: string) => times.set(id, (times.get(id) ?? 0) + 1);
const done = (p: Place, effects?: Follows): ResourceChanged => { changes(p.id); announce("manage"); return { subject: p.id, revision: revisionOf(p.id), ...(effects && { effects: named(effects) }) }; };
/** Gives just these effects their name. */
const named = (follows: Follows): Effects => ({ ...follows, digest: [...JSON.stringify(follows)].reduce((n, c) => (Math.imul(n, 31) + c.charCodeAt(0)) >>> 0, 7).toString(16) });
/** Asks back where it does more than was asked for, until just that was said to be meant. */
const besides = (follows: Follows, confirmed: string | undefined) => { const effects = named(follows); return JSON.stringify(follows) !== JSON.stringify(NONE) && confirmed !== effects.digest ? { reason: "unconfirmed" as const, effects } : null; };
/** The ids that were typed, for a second time the same one is told. */
const ids = new Map<string, string>();
let made = 0;

export function addUnit({ name }: AddUnit): ResourceChanged {
  if (!mayAll()) return refuse("not_allowed");
  const unit: Place = { id: `place-made-${++made}`, kind: "unit", name: name.trim(), parent: "instance", actions: ["delegate", "manage_grants", "manage_members", "manage_rooms"] as unknown as Place["actions"], origin: "declared", retired: false, platform: null, primary: !standing.all.some((p) => p.primary), listing: null, settings: null };
  const is = taken(name, unit, unit);
  if (is) return refuse(is);
  standing.all.push(unit);
  record("group_added", unit.id, { name: unit.name! });
  return done(unit);
}
export function addRoom({ kind, platform, native_id: native, unit: to, name, confirmed }: AddRoom): ResourceChanged {
  const server = kind === "add_space", unit = one(to), guild = platform === "discord" && !server ? standing.all.find((p) => p.id === ids.get(`discord ${native.split("/")[0]}`)) : undefined;
  if (!(server ? SERVERS : GROUPS)[platform]?.test(native)) return refuse("no_such_place");
  if (unit?.kind !== "unit" || !may(unit)) return refuse("no_such_unit");
  if (server && !mayAll()) return refuse("not_allowed");
  if (platform === "discord" && !server && (!guild || guild.parent !== unit.id || guild.waiting)) return refuse("no_such_place");
  const there = one(ids.get(`${platform} ${native}`));
  if (there?.removed && there.parent === unit.id) return restoreResource({ kind: "restore_resource", subject: there.id, revision: revisionOf(there.id), ...(confirmed && { confirmed }) });
  if (there) return refuse(there.removed ? "other_unit" : "already_registered");
  const at: Place = { id: `room-made-${made + 1}`, kind: server ? "space" : "room", name: name?.trim() || null, parent: guild?.id ?? unit.id, actions: ["manage_rooms"] as unknown as Place["actions"], origin: "declared", retired: false, platform, primary: null, listing: null, settings: guild ? begins(serverOf(guild.id)) : null, ...(!guild && { waiting: { since: ago(0), by: you, member_list: platform !== "telegram" } }) };
  const is = name ? taken(name, at, unit) : null;
  if (is) return refuse(is);
  // Whether those who are there are new to the group is known of a channel alone.
  const effects = { ...NONE, new_people: guild ? 0 : null, others_can_join: guild ? false : platform === "telegram" ? true : null }, asks = besides(effects, confirmed);
  if (asks) return asks;
  made++;
  ids.set(`${platform} ${native}`, at.id);
  if (name) labels.set(at.id, name.trim());
  if (guild) at.actions = guild.actions;
  else added.set(at.id, Date.now());
  standing.all.push(at);
  record("room_added", at.id, { name: at.name ?? platform });
  return done(at, effects);
}

/** What stands in the way before anything of one is looked at. */
function first(subject: string, revision: string): Place | ResourceChanged {
  if (befalls("first")) { changes(subject); announce("manage"); }
  const at = one(subject);
  if (!at || !may(at)) return refuse("not_allowed");
  return revision === revisionOf(subject) ? at : { reason: "stale_revision", revision: revisionOf(subject) };
}
const isPlace = (x: Place | ResourceChanged): x is Place => "kind" in x;

/** What somebody else makes of the very same things, who is first. */
const otherwise = (set: ChangeResource["set"]) => Object.fromEntries(Object.entries(set).map(([key, to]) => [key, key === "name" || key === "purpose" ? "What Theo wrote" : Array.isArray(to) ? to.slice(1) : !to]));
export function changeResource({ subject, revision, set }: ChangeResource): ResourceChanged {
  if (befalls("first")) changeResource({ kind: "change_resource", subject, revision: revisionOf(subject), set: otherwise(set) });
  const at = first(subject, revision);
  if (!isPlace(at)) return at;
  if (at.retired) return refuse("not_allowed");
  if (at.waiting) return refuse("waiting");
  if (("tools" in set || "location_disclosure" in set) && !mayAll()) return refuse("not_allowed");
  if (("home_room" in set || "voice" in set) && !may(one(at.parent))) return refuse("not_allowed");
  const unit = unitOf(at), server = one(at.parent), is = set.name ? taken(set.name, at, unit) : at.kind === "unit" && "name" in set ? "no_name" as const : null;
  if (is) return refuse(is);
  if ("name" in set) { if (set.name) labels.set(at.id, set.name.trim()); else labels.delete(at.id); if (at.kind === "unit") at.name = set.name!.trim(); }
  if (isServer(at)) {
    const { name: _, ...rest } = set, now = { ...serverOf(at.id), ...(rest as Partial<NonNullable<Place["server"]>>) };
    servers.set(at.id, now);
    for (const room of inside(at.id).filter((r) => r.settings)) for (const key of ["ambient", "location_disclosure", "tools"] as const) if (!ownOf(room).includes(key)) Object.assign(room.settings!, { [key]: now[key] });
  } else if (at.kind === "room") {
    const { name: _, ...rest } = set, now: Record<string, unknown> = { ...at.settings };
    let theirs = ownOf(at);
    for (const [key, value] of Object.entries(rest)) {
      const follows = value === null && key !== "purpose";
      if (follows && !isServer(server)) return refuse("not_a_setting");
      now[key] = follows ? serverOf(server!.id)[key as "ambient"] : value;
      if (key === "ambient" || key === "location_disclosure" || key === "tools") theirs = follows ? theirs.filter((k) => k !== key) : [...new Set([...theirs, key])] as typeof theirs;
    }
    if (isServer(server)) own.set(at.id, theirs);
    for (const room of standing.all) if (room.id !== at.id && room.settings) {
      if (set.home_room && unitOf(room).id === unit.id) room.settings = { ...room.settings, home_room: false };
      if (set.voice && room.parent === at.parent) room.settings = { ...room.settings, voice: false };
    }
    at.settings = now as RoomSettings;
  }
  // Which part it was, and never what somebody wrote in it.
  for (const field of Object.keys(set)) record(at.kind === "unit" ? "group_changed" : "room_changed", at.id, { name: at.name ?? "", field });
  return done(at);
}

const all = (at: Place) => [at.id, ...inside(at.id).map((p) => p.id)];
/** Of what goes along: its rooms that are there, and what was still to be told in one of them. */
const goes = (at: Place): Pick<Follows, "home_room" | "room_count" | "reminders"> => { const rooms = isServer(at) ? inside(at.id).filter((p) => !p.retired) : [at]; return { home_room: rooms.some((p) => p.settings?.home_room), room_count: isServer(at) ? rooms.length : 0, reminders: rooms.some((p) => p.settings?.home_room && p.settings.proactive) ? 2 : 0 }; };

export function moveResource({ subject, revision, unit: to, confirmed }: MoveResource): ResourceChanged {
  const at = first(subject, revision), unit = one(to);
  if (!isPlace(at)) return at;
  if (at.retired || at.kind === "unit" || !mayAll()) return refuse("not_allowed");
  if (at.waiting) return refuse("waiting");
  if (isServer(one(at.parent))) return refuse("with_its_server");
  const was = unitOf(at);
  if (unit?.kind !== "unit" || unit.id === was.id) return refuse("no_such_unit");
  const who = (s: { subject: "anyone" | { id: string } }) => (s.subject === "anyone" ? s.subject : s.subject.id), denies = (id: string) => standing.among(id).filter((s) => s.effect === "deny" && s.action !== "direct").map((s) => `${who(s)} ${s.action}`);
  if (denies(was.id).some((d) => !denies(unit.id).includes(d))) return refuse("loses_denial");
  const sees = (person: string, ...where: string[]) => { const those = standing.among(...where).filter((s) => s.action === "view" && [person, "anyone"].includes(who(s))); return those.length > 0 && those.every((s) => s.effect === "allow"); };
  if (standing.among(...all(at), unit.id).some((s) => sees(who(s), ...all(at), unit.id) && !sees(who(s), ...all(at), was.id))) return refuse("opens_history");
  const is = taken(labels.get(at.id) ?? at.name ?? "", at, unit);
  if (is) return refuse(is);
  const by = (id: string) => standing.among(id).filter((s) => s.effect === "allow" && s.action !== "direct").map((s) => ({ action: s.action as Shared, key: `${who(s)} ${s.action}` }));
  const only = (some: string, others: string) => [...new Set(by(some).filter((x) => !by(others).some((y) => y.key === x.key)).map((x) => x.action))];
  const effects = { ...NONE, ...goes(at), new_people: null, others_can_join: null, gained: only(unit.id, was.id), lost: only(was.id, unit.id), history_stays: true }, asks = besides(effects, confirmed);
  if (asks) return asks;
  at.parent = unit.id;
  for (const room of [at, ...inside(at.id)]) if (room.settings) room.settings = { ...room.settings, home_room: false };
  record("room_moved", at.id, { name: at.name ?? "" });
  return done(at, effects);
}
export function removeResource({ subject, revision, confirmed }: RemoveResource): ResourceChanged {
  const at = first(subject, revision);
  if (!isPlace(at)) return at;
  if (at.retired) return refuse("not_allowed");
  if (at.kind === "unit") {
    if (!mayAll()) return refuse("not_allowed");
    if (at.primary) return refuse("primary");
    if (inside(at.id).some((p) => !p.removed)) return refuse("not_empty");
  }
  const anyone = [...new Set(standing.among(...all(at)).filter((s) => s.subject === "anyone" && s.effect === "allow").map((s) => s.action))].sort() as Effects["anyone_loses"];
  const effects = { ...NONE, ...goes(at), anyone_loses: anyone }, asks = besides(effects, confirmed);
  if (asks) return asks;
  standing.ends(all(at), false);
  delete at.waiting;
  Object.assign(at, { retired: true, removed: true, actions: ["manage_rooms"] });
  for (const room of inside(at.id)) Object.assign(room, { retired: true });
  if (at.settings) at.settings = { ...at.settings, home_room: false, voice: false };
  record("room_removed", at.id, { name: at.name ?? "" });
  return done(at, effects);
}
export function restoreResource({ subject, revision, confirmed }: RestoreResource): ResourceChanged {
  const at = first(subject, revision);
  if (!isPlace(at)) return at;
  if (!at.removed) return refuse("not_removed");
  if (at.kind !== "room" && !mayAll()) return refuse("not_allowed");
  const back = () => { delete at.removed; at.retired = false; };
  if (at.kind === "unit") { back(); at.actions = ["delegate", "manage_grants", "manage_members", "manage_rooms"] as unknown as Place["actions"]; return done(at); }
  if (unitOf(at).removed) return refuse("no_such_unit");
  if (isServer(one(at.parent)) && one(at.parent)!.removed) return refuse("with_its_server");
  const listed = new Set(standing.among(...all(at)).filter((s) => s.effect === "allow" && s.subject !== "anyone" && s.sources.every((from) => from.kind === "member_list")).map((s) => (s.subject as { id: string }).id));
  const effects = { ...NONE, new_people: null, others_can_join: null, listed_people_lose: listed.size }, asks = besides(effects, confirmed);
  if (asks) return asks;
  standing.ends(all(at), true);
  back();
  if (isServer(one(at.parent))) { at.settings = begins(serverOf(at.parent!)); own.delete(at.id); at.actions = one(at.parent)!.actions; }
  else { at.settings = null; at.waiting = { since: ago(0), by: you, member_list: at.platform !== "telegram" }; added.set(at.id, Date.now()); }
  if (isServer(at)) { servers.set(at.id, CLOSED); for (const room of inside(at.id)) if (!room.removed) room.retired = false; }
  record("room_added", at.id, { name: at.name ?? "" });
  return done(at, effects);
}
