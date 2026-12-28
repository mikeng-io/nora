// What whoever looks after something reads there (docs/design/web/manage.md): the places, and what was given to whom in them. Statements, never a verdict.
import { api, every, read, type Schemas } from "./client";
import type { Registered } from "./panel";

/** One place that the one who asks manages, with the management actions they hold there. One whose parent is not theirs has none, so there may be several tops. */
export type Place = Schemas["ResourceItem"] & Registered;
/** The management action over groups, servers and rooms, which the contract does not name yet. */
/** Whether she takes part there: one that waits for its sign or was taken away is told only to whoever may manage it, and nobody has anything there. */
export const isHere = (place: Place) => !place.waiting && !place.removed;
export const managesRooms = (place: Place | undefined) => !!place && (place.actions as string[]).includes("manage_rooms");
export type RoomSettings = Schemas["RoomSettingsItem"];
/** One statement with the place it stands on. It stands while any of its sources holds it; one that is not in force is written and has no effect yet, or none any more. */
export type Statement = Schemas["PlacedStatementItem"] & { subject: Holder["subject"] };
/** What a statement allows or denies, as docs/design/identity/access.md names them. */
export type Action = Statement["action"];
/** Somebody, or anyone, with every statement of theirs within a place that the one who asks may read. */
export type Holder = Schemas["HoldingsItem"];

/** Somebody within a place, with their accounts there. Of one that is known by a statement alone it is not known whether they are suspended. `ready`, whether they have what a management action needs, is null where that is not known, which is never a no. */
export type Somebody = Omit<Schemas["PersonItem"], "suspended"> & { suspended: boolean | null };
/** One statement given to somebody or taken back, through one of its sources; another may still hold it. */
export type Change = Schemas["ChangeItem"];

export const stated = ({ subject, statements }: Holder): Statement[] => statements.map((s) => ({ ...s, subject }));

/** Whether the one who asks may read there who may talk and look. */
export const readable = (place: Place) => place.actions.some((action) => action === "manage_grants" || action === "delegate");

const most = { limit: 50 }, after = (cursor: string | null) => (cursor === null ? most : { ...most, cursor });
export const places = () => every((cursor) => read(api.GET("/v1/management/resources", { params: { query: after(cursor) } })));

/** Every statement on one place itself. */
export async function standing(resource: string): Promise<Statement[]> {
  const { payload } = await every((cursor) => read(api.GET("/v1/management/statements", { params: { query: { resource, ...after(cursor) } } })));
  return (payload?.items ?? []).map((s) => ({ ...s, resource }));
}

const listHolders = (within: string, cursor: string | null) => read(api.GET("/v1/management/subjects", { params: { query: { within, ...after(cursor) } } }));
const listPeople = (within: string, cursor: string | null) => read(api.GET("/v1/management/people", { params: { query: { within, ...after(cursor) } } }));
/** A name is never written into an address, for those are logged. */
const search = (collection: "subjects" | "people", within: string, words: string, cursor: string | null) => read(api.POST("/v1/management/queries", { body: { collection, within, words, cursor, ...most } as Schemas["people.query"] | Schemas["subjects.query"] }));

/** Those who hold something within a place, some at a time, anyone first and then by name; or only those with some letters in their name. */
export const holders = (within: string, named: string, cursor: string | null) => (named ? (search("subjects", within, named, cursor) as ReturnType<typeof listHolders>) : listHolders(within, cursor));
/** Everybody Nora knows within a place, some at a time, in the same order as those who hold something there. */
export const people = (within: string, named: string, cursor: string | null) => (named ? (search("people", within, named, cursor) as ReturnType<typeof listPeople>) : listPeople(within, cursor));

/** What was given to somebody, or to anyone, and taken back within a place, newest first. */
export const changes = (within: string, person: string, cursor: string | null) => read(api.GET("/v1/management/changes", { params: { query: { within, person, ...after(cursor) } } }));

/** Everybody who was given a management action within a place, with those statements alone. The one over rooms is asked for where Nora knows it (`rooms`), for she refuses a name that she does not know. */
export const keepers = (within: string, rooms: boolean) => {
  const action = ["manage_members", "manage_grants", "manage_settings", "manage_credentials", "delegate", ...(rooms ? ["manage_rooms"] : [])] as Action[];
  return every((cursor) => read(api.GET("/v1/management/subjects", { params: { query: { within, action, ...after(cursor) } } })));
};
