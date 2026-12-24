// Being allowed in a room and being in it are two things (docs/design/web/manage.md).
import type { Schemas } from "../api/client";
import type { Place, Somebody, Statement } from "../api/managed";
import { above, allows, effective, given, type Given, type Stands, type Who } from "./access";

/** Whether somebody is on a member list, as it was last read whole. */
export type There = Schemas["MemberListItem"]["state"];
/** Where somebody was let in: a room, or a server as a whole, whether they are there, and what they were given in it. */
export type Spot = { place: Place; is: Given; own: Statement[]; there: There };

const serverOf = (places: Place[], room: Place) => places.find((p) => p.id === room.parent && p.kind === "space");
const beside = (p: Place) => !p.retired && (p.kind === "room" || p.kind === "space");

/** A channel has no list but its server's. */
export function whereIs({ member_lists }: Somebody, places: Place[], place: Place): There {
  const of = (id: string | undefined) => member_lists.find((l) => l.resource === id)?.state;
  return of(place.id) ?? of(serverOf(places, place)?.id) ?? "unknown";
}

/** What was given and denied for a place, there and for all around it. What is not in force yet is left out where the same is in force further out. */
export function standing(stands: Stands, who: Who, places: Place[], place: Place): Statement[] {
  const all = [place, ...above(places, place)].flatMap((p) => effective(stands, who, places, p).own);
  return all.filter((s) => s.in_force || !all.some((o) => o.in_force && o.action === s.action && o.effect === s.effect));
}

/** Every room and server of a unit with whether somebody is there and what holds for them, rooms first. A channel is told apart only where something else holds in it than in its server. */
export function spots(stands: Stands, member: Somebody, places: Place[]): Spot[] {
  const at = (place: Place): Spot => { const own = standing(stands, member.id, places, place); return { place, own, is: given(own), there: whereIs(member, places, place) }; };
  const all = places.filter(beside).filter((p) => { const server = serverOf(places, p); return !server || at(server).is !== at(p).is; }).map(at);
  return [...all.filter(({ place }) => place.kind === "room"), ...all.filter(({ place }) => place.kind === "space")];
}
/** Those of them where they were let in. */
export const letIn = (all: Spot[]) => all.filter(({ is }) => allows(is));
