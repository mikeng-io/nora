import { infiniteQueryOptions, queryOptions } from "@tanstack/react-query";
import { api, every, read, Unavailable } from "./client";
import { sampled } from "./demo";
import { portalLines } from "./messages";
import { pace } from "../now";
import { liveMusic } from "./sample/music";
import { proposed, readable, type Me, type Read, type Statement } from "./proposed";

/** A proposed read, held to the same rule as a real one: unavailable is thrown, never shown as empty. */
export async function proposal<T>(call: Promise<Read<T>>): Promise<Read<T>> {
  const answer = await call;
  if (answer.outcome === "unavailable") throw new Unavailable(answer.when);
  return answer;
}

/** Who is signed in. Nora names one person, the one who asks; anything else says nobody. */
async function own(): Promise<Read<Me>> {
  const { outcome, when, payload } = await read(api.GET("/v1/management/identities"));
  const [person, ...others] = payload?.items ?? [];
  if (!person || others.length) throw new Unavailable(when);
  // No route says yet whether Manage is theirs, and the operator never signs in here: only the sample shows both.
  return { outcome, when, payload: { person: { id: person.id, name: person.display_name }, may_manage: sampled, operator: sampled } };
}

export const q = {
  rooms: queryOptions({ queryKey: ["rooms"], queryFn: () => read(api.GET("/v1/management/rooms")) }),
  people: queryOptions({ queryKey: ["people"], queryFn: () => proposal(proposed.people()) }),
  accounts: queryOptions({ queryKey: ["accounts"], queryFn: () => read(api.GET("/v1/management/accounts")) }),
  sessions: queryOptions({ queryKey: ["sessions"], queryFn: () => read(api.GET("/v1/management/sessions")) }),
  positions: queryOptions({ queryKey: ["positions"], queryFn: () => read(api.GET("/v1/presence/positions")) }),
  claims: (unit: string) =>
    queryOptions({ queryKey: ["claims", unit], queryFn: () => read(api.GET("/v1/graph/claims", { params: { query: { unit } } })) }),
  documents: queryOptions({ queryKey: ["documents"], queryFn: () => every((cursor) => read(api.GET("/v1/files/documents", { params: { query: cursor ? { cursor } : {} } }))) }),
  documentSearch: (query: string) =>
    queryOptions({
      queryKey: ["documents", "search", query],
      queryFn: () => read(api.POST("/v1/files/queries", { body: { collection: "documents", query, cursor: null, limit: 25, state: "active" } })),
    }),
  document: (id: string) =>
    queryOptions({ queryKey: ["documents", id], queryFn: () => read(api.GET("/v1/files/documents/{id}", { params: { path: { id } } })) }),
  revisions: (id: string) =>
    queryOptions({
      queryKey: ["documents", id, "revisions"],
      queryFn: () => read(api.GET("/v1/files/documents/{id}/revisions", { params: { path: { id } } })),
    }),

  /** How those the viewer may see chose to be drawn. */
  looks: queryOptions({ queryKey: ["looks"], queryFn: () => proposal(proposed.looks()), staleTime: Infinity }),
  week: queryOptions({ queryKey: ["map-week"], queryFn: () => proposal(proposed.mapWeek()), staleTime: Infinity }),
  /** Who is signed in. The frame alone reads it, always afresh; every page takes it from the session. */
  me: (asking: number) => queryOptions({ queryKey: ["me", asking], queryFn: own, networkMode: "always", staleTime: 0, gcTime: 0 }),
  /** The room from its latest lines back, as far as the person has gone. All of that is read again each time, so nothing stays that may no longer be seen. */
  portalLines: infiniteQueryOptions({
    queryKey: ["portal-lines"],
    queryFn: ({ pageParam }) => portalLines(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.payload?.before ?? null,
  }),
  progress: queryOptions({ queryKey: ["progress"], queryFn: () => proposal(proposed.progress()) }),
  threadExtra: (id: string) => queryOptions({ queryKey: ["thread-extra", id], queryFn: () => proposal(proposed.threadExtra(id)) }),
  draft: (id: string) => queryOptions({ queryKey: ["draft", id], queryFn: () => proposal(proposed.draft(id)) }),
  offer: (id: string) => queryOptions({ queryKey: ["offer", id], queryFn: () => proposal(proposed.offer(id)) }),
  roomPeople: (room: string) => queryOptions({ queryKey: ["room-people", room], queryFn: () => proposal(proposed.roomPeople(room)) }),
  roomThreads: (room: string) => queryOptions({ queryKey: ["room-threads", room], queryFn: () => proposal(proposed.roomThreads(room)) }),
  room: (id: string) => queryOptions({ queryKey: ["rooms", id], queryFn: () => read(api.GET("/v1/management/rooms/{id}", { params: { path: { id } } })) }),
  nora: queryOptions({ queryKey: ["nora"], queryFn: () => proposal(proposed.nora()) }),
  doctrine: queryOptions({ queryKey: ["doctrine"], queryFn: () => proposal(proposed.doctrine()) }),
  tools: queryOptions({ queryKey: ["tools"], queryFn: () => proposal(proposed.tools()) }),
  skills: queryOptions({ queryKey: ["skills"], queryFn: () => proposal(proposed.skills()) }),
  lessons: queryOptions({ queryKey: ["lessons"], queryFn: () => proposal(proposed.lessons()) }),
  files: queryOptions({ queryKey: ["files"], queryFn: () => proposal(proposed.files()) }),
  clients: queryOptions({ queryKey: ["clients"], queryFn: () => proposal(proposed.clients()) }),
  passkeys: queryOptions({ queryKey: ["passkeys"], queryFn: () => proposal(proposed.passkeys()) }),
  choices: queryOptions({ queryKey: ["choices"], queryFn: () => proposal(proposed.choices()) }),
  /** The development server sends no notices, so with it the music is asked for again and again. */
  music: queryOptions({ queryKey: ["music"], queryFn: () => proposal(proposed.music()), refetchInterval: liveMusic ? 2_000 : false }),
  musicFind: (text: string) => queryOptions({ queryKey: ["music-find", text], queryFn: () => proposal(proposed.musicFind(text)), staleTime: 300_000 }),
  /** They are worked out while the song is fetched, so a new one may take a moment. */
  musicLevels: (track: string) => queryOptions({ queryKey: ["music-levels", track], queryFn: () => proposal(proposed.musicLevels(track)), staleTime: Infinity }),
  health: queryOptions({ queryKey: ["health", "parts"], queryFn: () => proposal(proposed.health()), refetchInterval: () => 60_000 / pace() }),
  interruptions: (id: string) => queryOptions({ queryKey: ["health", id], queryFn: () => proposal(proposed.interruptions(id)), refetchInterval: () => (4 * 60_000) / pace() }),
  /** What the one who asks manages, with every statement on it that they may read: a place at a time, and shown only once all of it is there. Statements do not say where they stand, so the page keeps it with them. */
  managed: queryOptions({
    queryKey: ["managed", "places"],
    queryFn: async () => {
      const { payload: places, ...answer } = await proposal(proposed.resources());
      const each = await Promise.all((places ?? []).filter(readable).map(async ({ id }) => ((await proposal(proposed.statements(id))).payload ?? []).map((s): Statement => ({ ...s, place: id }))));
      return { ...answer, payload: places && { places, statements: each.flat() } };
    },
  }),
  managedPeople: (within: string) => queryOptions({ queryKey: ["managed", "people", within], queryFn: () => proposal(proposed.managedPeople(within)) }),
};
