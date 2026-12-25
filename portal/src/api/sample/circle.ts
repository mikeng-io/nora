// Sample answers about people and the places they keep, typed by the generated contract.
import type { components, paths } from "../contract.gen";
import { ok, nothing, page, people, rooms, UNIT } from "./common";
import { samplePlaces } from "./days";
import { announce, sampleState } from "./state";

type S = components["schemas"];
const { you, theo, mei, ravi } = people;
const members: Record<string, { id: string; name: string }[]> = { [rooms.hikers.id]: [mei, ravi, theo, you].sort((a, b) => a.name.localeCompare(b.name)), [rooms.flat.id]: [you, theo], [rooms.crag.id]: [mei, theo, you] };

const identity = ({ id, name }: { id: string; name: string }): S["IdentityItem"] => ({
  id, name, self: id === you.id, look: sampleState.looks.get(id) ?? null,
  ...(id === you.id && { recognition: sampleState.recognition, social_reading: { state: sampleState.socialReading ? "on" : "off", since: null } }),
}) as S["IdentityItem"];

/** Whoever asks, first, and then by name those they share a room with. */
export function identities(limit = 25): S["identities.list"] {
  const all = [you, mei, ravi, theo];
  return ok({ ...page(all.slice(0, limit).map(identity), "self,name,id"), next_cursor: limit < all.length ? "more" : null });
}
export function identityItem(id: string): S["identities.item"] | null {
  const found = Object.values(people).find((p) => p.id === id);
  return found ? ok(identity(found)) : null;
}
export function roomMembers(room: string): S["room_members.list"] | null {
  return members[room] ? ok(page(members[room], "name,id")) : null;
}
/** The rooms, or those where the viewer sees somebody. */
export function roomList(person: string | null = null): S["rooms.list"] {
  const shown = Object.values(rooms).filter((r) => !person || members[r.id]!.some((p) => p.id === person));
  return shown.length ? ok(page(shown, "name")) : nothing();
}

const done = <T extends { outcome: string }>(payload: T) => ({ ...ok(payload), outcome: payload.outcome });
type Management = paths["/v1/management/operations"]["post"]["requestBody"]["content"]["application/json"];
export function wear({ id, look }: Extract<Management, { kind: "profile" }>) {
  sampleState.looks.set(you.id, look);
  announce("people");
  return done({ id, kind: "profile", subject: null, outcome: "complete", reason: null });
}

export const places = (): S["places.list"] => ok(page(samplePlaces(), "id"));

type Intake = paths["/v1/intake/operations"]["post"]["requestBody"]["content"]["application/json"];
type OnPlace = Extract<Intake, { kind: "save_place" | "rename_place" | "remove_place" }>;
/** Saves, renames or removes a place, once for each operation's id. */
export function onPlace(op: OnPlace) {
  const before = sampleState.placeOperations.get(op.id);
  if (before) return done(before);
  const all = samplePlaces(), place = "subject" in op ? all.find((p) => p.id === op.subject) : undefined;
  const taken = "name" in op && all.some((p) => p.unit && p !== place && p.name.toLowerCase() === op.name.toLowerCase());
  const reason: S["PlaceOperationItem"]["reason"] = op.kind === "save_place" ? (op.unit !== UNIT ? "no_such_unit" : taken ? "name_taken" : null)
    : !place?.unit ? "no_such_place"
    : place.revision === null || (op.kind === "rename_place" && place.saved_by?.id !== you.id) ? "not_yours"
    : place.revision !== op.revision ? "stale_revision" : taken ? "name_taken" : null;
  const subject = op.kind !== "save_place" ? op.subject : reason ? null : `place-added-${sampleState.places.size + 1}`;
  const at = new Date().toISOString();
  const item: S["PlaceOperationItem"] = { id: op.id, kind: op.kind, subject, reason, outcome: reason === "not_yours" ? "denied" : reason ? "rejected" : "complete", revision: null, recorded_at: at };
  sampleState.placeOperations.set(op.id, item);
  if (reason) return done(item);
  if (op.kind === "save_place") sampleState.places.set(subject!, { id: subject!, name: op.name, kind: "saved", people: [], unit: op.unit, unit_primary: true, room: null, coordinate: op.coordinate, radius_m: op.radius_m ?? 75, note: op.note ?? null, saved_by: you, saved_at: at, revision: 1 });
  else if (op.kind === "rename_place") sampleState.places.set(place!.id, { ...place!, name: op.name, revision: op.revision + 1 });
  else sampleState.places.set(place!.id, null);
  announce("map");
  return done(item);
}
