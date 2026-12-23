// What whoever looks after something reads there (docs/design/web/manage.md): the places, and what was given to whom in them. Statements, never a verdict.
import { api, every, read, type Schemas } from "./client";

/** One place that the one who asks manages, with the management actions they hold there. One whose parent is not theirs has none, so there may be several tops. */
export type Place = Schemas["ResourceItem"];
export type RoomSettings = Schemas["RoomSettingsItem"];
/** One statement with the place it stands on. It stands while any of its sources holds it; one that is not in force is written and has no effect yet, or none any more. */
export type Statement = Schemas["PlacedStatementItem"] & { subject: Holder["subject"] };
/** What a statement allows or denies, as docs/design/identity/access.md names them. */
export type Action = Statement["action"];
/** Somebody, or anyone, with every statement of theirs within a place that the one who asks may read. */
export type Holder = Schemas["HoldingsItem"];

/** One statement given to somebody or taken back, through one of its sources; another may still hold it. Who did it is not always recorded. */
export type Change = Pick<Statement, "resource" | "subject" | "action" | "effect"> & { kind: "given" | "taken_back"; source: Statement["sources"][number]; changed_at: string; changed_by: { id: string; name: string | null } | null };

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

/** Those who hold something within a place, some at a time, anyone first and then by name; or only those with some letters in their name. */
export const holders = (within: string, named: string, cursor: string | null) =>
  // A name is never written into an address, for those are logged.
  // One path answers for every collection there is a search in, so what comes back is said to be of the one asked for.
  read<Schemas["subjects.list"]>(named ? (api.POST("/v1/management/queries", { body: { collection: "subjects", within, words: named, cursor, person: null, ...most } }) as Promise<{ data?: Schemas["subjects.list"]; error?: unknown; response: Response }>) : api.GET("/v1/management/subjects", { params: { query: { within, ...after(cursor) } } }));

/** Everybody who was given a management action within a place, with those statements alone. */
export const keepers = (within: string) =>
  every((cursor) => read(api.GET("/v1/management/subjects", { params: { query: { within, action: ["manage_members", "manage_grants", "delegate"], ...after(cursor) } } })));
