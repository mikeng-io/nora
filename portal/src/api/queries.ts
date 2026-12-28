import { infiniteQueryOptions, queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, every, read, some, Unavailable, type Schemas, type ThreadItem } from "./client";
import { sampled } from "./demo";
import { changes, holders, keepers, people, places, standing } from "./managed";
import { portalLines } from "./messages";
import { knownUnits } from "./units";
import { t } from "../i18n";
import { now, nowMs, pace } from "../now";
import { calendarDay, dayOfDate, onDay } from "../time";
import type { MapPlace, Me, Read, Whole } from "./proposed";

/** A place in a list that is read to its end: the largest page Nora gives, for each waits for the one before it. */
export const after = (cursor: string | null) => ({ limit: 50, ...(cursor && { cursor }) });

/** The asker, marked by Nora: they come first, so one is enough and she works out nobody else. */
async function asker() {
  const { outcome, when, payload } = await read(api.GET("/v1/management/identities", { params: { query: { limit: 1 } } }));
  return { outcome, when, person: payload?.items.find((p) => p.self) };
}

/** Whether Nora recognises the one who asks in pictures. She leaves it out when she could not read it, which is never "off". */
async function recognised(): Promise<Read<Schemas["RecognitionItem"]>> {
  const { outcome, when, person } = await asker();
  const recognition = person?.recognition;
  if (!recognition) throw new Unavailable(when);
  return { outcome, when, payload: recognition };
}

/** Whether she reads what the one who asks posts in public. Null where she could not tell, which is never "off". */
async function socialReading(): Promise<Read<{ state: "on" | "off" | null }>> {
  const { outcome, when, person } = await asker();
  if (!person) throw new Unavailable(when);
  return { outcome, when, payload: { state: person.social_reading?.state ?? null } };
}

/** Which ways in there are here, the same for everybody. */
async function ways(): Promise<Schemas["sign_in.ways.response"]> {
  const { data } = await api.POST("/v1/sign-in/ways", { body: {} }).catch(() => ({ data: undefined }));
  if (!data) throw new Unavailable();
  return data;
}

/** How long until the first of the open requests lapses, which no notice tells. */
function lapses(links: Schemas["links.list"] | undefined): number | false {
  const until = (links?.payload?.items ?? []).map((l) => Date.parse(l.until));
  return until.length > 0 && Math.min(Math.max((Math.min(...until) - nowMs()) / pace(), 5_000), 60 * 60_000);
}

/** Who is signed in. Nora marks the one who asks; an answer without the mark says nobody. */
export async function own(): Promise<Read<Me> & { asker: Schemas["IdentityItem"] }> {
  const { outcome, when, person } = await asker();
  if (!person) throw new Unavailable(when);
  // The operator never signs in here: only the sample shows theirs.
  return { outcome, when, payload: { person: { id: person.id, name: person.name ?? t("nav.you") }, operator: sampled }, asker: person };
}

/** Puts what Nora said of the asker, when she was asked who it is, where a page would else ask the same again. */
export function saidAlready(client: QueryClient, { outcome, when, asker }: Awaited<ReturnType<typeof own>>) {
  const { recognition, social_reading } = asker;
  if (recognition) client.setQueryData(q.recognition.queryKey, { outcome, when, payload: recognition });
  if (social_reading?.state) client.setQueryData(q.choices.queryKey, { outcome, when, payload: { state: social_reading.state } });
}

/** Everyone the viewer may see, themselves first and each with how they are drawn. While Nora cannot tell whom they see, it is they alone and not `complete`. */
const everybody = () => every((cursor) => read(api.GET("/v1/management/identities", { params: { query: after(cursor) } })));

async function placesKept() {
  const got = await every((cursor) => read(api.GET("/v1/presence/places", { params: { query: after(cursor) } })));
  return { ...got, payload: got.payload && { ...got.payload, items: got.payload.items.map((p): MapPlace => ({ ...p, at: [p.coordinate.longitude, p.coordinate.latitude] })) } };
}

/** Many parts of a page watch what is on the map. One that appears because a read failed must not set it off again, or the two go round without end. */
const WATCHED = { retryOnMount: false } as const;
/** What every read of a day is kept under, and after it the day's own date. */
export const DAYS = ["map", "days"];
/** And every sum over days. */
export const STATISTICS = ["statistics"];
/** How far the record of a day usually runs behind: a phone at rest reports every half hour, and the day is worked out after that. */
export const LAG = 60 * 60_000;
const over = (date: string) => onDay(dayOfDate(date) + 1) + LAG;
/** A list of one day. One read whole after the day was over is not asked for again; until then it may grow without a new position. */
const dayList = <T extends { when: string; payload: { complete: boolean } | null }>(date: string, list: string, read: (query: { date: string; limit: number; cursor?: string }, signal: AbortSignal) => Promise<T>) => queryOptions({
  queryKey: [...DAYS, date, list],
  // Somebody who steps on to another day waits for this one no longer, and Nora need not go on.
  queryFn: ({ signal }) => every((cursor) => read({ date, limit: 200, ...(cursor && { cursor }) }, signal) as Promise<never>) as Promise<T>,
  staleTime: ({ state: { data } }) => (data?.payload?.complete && Date.parse(data.when) > over(date) ? Infinity : 15_000),
  refetchInterval: () => nowMs() < over(date) && 5 * 60_000,
  ...WATCHED,
});

/** The open threads with an event that is not over, of each group that their rooms are in. */
async function coming(client: QueryClient): Promise<Read<Whole<ThreadItem>>> {
  const since = now().toISOString(), one = (unit: string) => every((cursor) => read(api.GET("/v1/graph/threads", { params: { query: { unit, since, ...after(cursor) } } })));
  const rooms = client.fetchQuery(q.rooms), going = new Map(knownUnits().map((unit) => [unit, one(unit)]));
  // One that is of no use any more, because its unit is gone, may fail as it likes.
  going.forEach((list) => list.catch(() => {}));
  const { when, payload } = await rooms;
  const lists = await Promise.all([...new Set(payload?.items.map((r) => r.unit))].map((unit) => going.get(unit) ?? one(unit)));
  return {
    outcome: "ok", when: lists[0]?.when ?? when,
    payload: { items: lists.flatMap((l) => l.payload?.items ?? []), complete: payload?.complete !== false && lists.every((l) => l.payload?.complete !== false) },
  };
}

export const q = {
  rooms: queryOptions({ queryKey: ["rooms"], queryFn: () => read(api.GET("/v1/management/rooms")) }),
  people: queryOptions({ queryKey: ["people"], queryFn: everybody }),
  person: (id: string) => queryOptions({ queryKey: ["people", id], queryFn: () => read(api.GET("/v1/management/identities/{id}", { params: { path: { id } } })) }),
  recognition: queryOptions({ queryKey: ["recognition"], queryFn: recognised }),
  accounts: queryOptions({ queryKey: ["accounts"], queryFn: () => read(api.GET("/v1/management/accounts")) }),
  sessions: queryOptions({ queryKey: ["sessions"], queryFn: () => read(api.GET("/v1/management/sessions")) }),
  /** The browsers of theirs that are told when Nora writes to the portal. */
  notified: queryOptions({ queryKey: ["notified-devices"], queryFn: () => read(api.GET("/v1/management/notified-devices")) }),
  positions: queryOptions({ queryKey: ["positions"], queryFn: () => read(api.GET("/v1/presence/positions")), ...WATCHED }),
  claims: (unit: string) =>
    queryOptions({ queryKey: ["claims", unit], queryFn: () => read(api.GET("/v1/graph/claims", { params: { query: { unit } } })) }),
  documents: queryOptions({ queryKey: ["documents"], queryFn: () => every((cursor) => read(api.GET("/v1/files/documents", { params: { query: after(cursor) } }))) }),
  /** Those that were put away, which no other list holds. */
  archived: queryOptions({ queryKey: ["documents", "list", "archived"], queryFn: () => every((cursor) => read(api.GET("/v1/files/documents", { params: { query: { state: "archived", ...after(cursor) } } }))) }),
  /** Those of one room. */
  documentsOf: (room: string, state: "active" | "archived" = "active") => queryOptions({ queryKey: ["documents", "list", state, room], queryFn: () => every((cursor) => read(api.GET("/v1/files/documents", { params: { query: { room, state, ...after(cursor) } } }))) }),
  documentSearch: (words: string, state: "active" | "archived", room: string | null = null) =>
    infiniteQueryOptions({
      queryKey: ["documents", "search", state, room, words],
      queryFn: ({ pageParam: cursor }) => read(api.POST("/v1/files/queries", { body: { collection: "documents", words, room, cursor, limit: 25, state } })),
      initialPageParam: null as string | null,
      getNextPageParam: (last) => last.payload?.next_cursor ?? null,
    }),
  document: (id: string) =>
    queryOptions({ queryKey: ["documents", id], queryFn: () => read(api.GET("/v1/files/documents/{id}", { params: { path: { id } } })) }),
  revisions: (id: string) =>
    queryOptions({
      queryKey: ["documents", id, "revisions"],
      queryFn: () => every((cursor) => read(api.GET("/v1/files/documents/{id}/revisions", { params: { path: { id }, query: after(cursor) } }))),
    }),
  revision: (id: string, n: number) =>
    queryOptions({
      queryKey: ["documents", id, "revisions", n],
      queryFn: () => read(api.GET("/v1/files/documents/{id}/revisions/{n}", { params: { path: { id, n: String(n) } } })),
    }),

  /* What lies on the map, each by itself, so that one that is missing leaves the others standing. A day is asked for by its date. */
  mapPlaces: queryOptions({ queryKey: ["map", "places"], queryFn: placesKept, ...WATCHED }),
  /** What is coming in all of the person's groups. That something is over is told by no notice. */
  mapEvents: queryOptions({ queryKey: ["map", "events"], queryFn: ({ client }) => coming(client), refetchInterval: () => (5 * 60_000) / pace(), ...WATCHED }),
  stays: (date: string) => dayList(date, "stays", (query, signal) => read(api.GET("/v1/presence/stays", { params: { query }, signal }))),
  /** Each with its line, for a day is asked for by its date; the page draws the line of one person alone. */
  trips: (date: string) => dayList(date, "trips", (query, signal) => read(api.GET("/v1/presence/trips", { params: { query }, signal }))),
  together: (date: string) => dayList(date, "together", (query, signal) => read(api.GET("/v1/presence/times-together", { params: { query }, signal }))),
  /** How somebody spent so many days, today among them. */
  statistics: (person: string, days: number) => queryOptions({
    queryKey: [...STATISTICS, person, days], staleTime: 5 * 60_000, ...WATCHED,
    queryFn: ({ signal }) => read(api.GET("/v1/presence/statistics", { params: { query: { person, since: new Date(onDay(calendarDay(nowMs()) - days + 1)).toISOString(), until: now().toISOString() } }, signal })),
  }),
  /** Who is signed in. The frame alone reads it, always afresh; every page takes it from the session. */
  me: (asking: number) => queryOptions({ queryKey: ["me", asking], queryFn: own, networkMode: "always", staleTime: 0, gcTime: 0 }),
  /** The room from its latest lines back, as far as the person has gone. All of that is read again each time, so nothing stays that may no longer be seen; only a notice begins with the newest page (./newest.ts). */
  portalLines: infiniteQueryOptions({
    queryKey: ["portal-lines"],
    queryFn: ({ pageParam }) => portalLines(pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (page) => page.payload?.before ?? null,
  }),
  /** That one which is on its way can no longer arrive is told by its time alone. */
  draft: (id: string) => queryOptions({ queryKey: ["draft", id], queryFn: () => read(api.GET("/v1/graph/drafts/{id}", { params: { path: { id } } })), refetchInterval: ({ state }) => state.data?.payload?.state === "approved" && 10_000 }),
  /** The person's own newest drafts. */
  drafts: queryOptions({ queryKey: ["draft", "newest"], queryFn: () => read(api.GET("/v1/graph/drafts", { params: { query: { limit: 50 } } })) }),
  /** What others pick is told by no notice, so an open question is read again now and then. */
  offer: (id: string) => queryOptions({ queryKey: ["offer", id], queryFn: () => read(api.GET("/v1/graph/offers/{id}", { params: { path: { id } } })), refetchInterval: ({ state }) => state.data?.payload?.state === "open" && 30_000 }),
  roomPeople: (room: string) => queryOptions({ queryKey: ["room-people", room], queryFn: () => every((cursor) => read(api.GET("/v1/management/rooms/{id}/members", { params: { path: { id: room }, query: after(cursor) } }))) }),
  roomThreads: (unit: string, room: string) => queryOptions({ queryKey: ["room-threads", unit, room], queryFn: () => every((cursor) => read(api.GET("/v1/graph/threads", { params: { query: { unit, room, ...after(cursor) } } }))) }),
  /** The rooms where the viewer sees somebody. */
  roomsWith: (person: string) => queryOptions({ queryKey: ["rooms", "with", person], queryFn: () => read(api.GET("/v1/management/rooms", { params: { query: { person } } })) }),
  room: (id: string) => queryOptions({ queryKey: ["rooms", id], queryFn: () => read(api.GET("/v1/management/rooms/{id}", { params: { path: { id } } })) }),
  /** What she can do. This list and the next come whole in one page, and their routes take no cursor. */
  tools: queryOptions({ queryKey: ["tools"], queryFn: () => read(api.GET("/v1/system/tools")) }),
  /** What was written for her, and with a unit also what she learned there. No notice tells that she learned something, so it is read again now and then. */
  skills: (unit?: string) => queryOptions({
    queryKey: unit ? ["skills", "learned", unit] : ["skills", "authored"],
    queryFn: () => read(api.GET("/v1/system/skills", { params: { query: unit ? { unit } : {} } })),
    ...(unit && { refetchInterval: 5 * 60_000 }),
  }),
  /** What Nora made and sent, newest first. */
  files: queryOptions({ queryKey: ["files"], queryFn: () => every((cursor) => read(api.GET("/v1/files/exports", { params: { query: after(cursor) } }))) }),
  filesOf: (room: string) => queryOptions({ queryKey: ["files", "room", room], queryFn: () => every((cursor) => read(api.GET("/v1/files/exports", { params: { query: { room, ...after(cursor) } } }))) }),
  /** What people sent in a room as files, newest first, some at a time. */
  attachments: (unit: string, room: string) => infiniteQueryOptions({
    queryKey: ["attachments", unit, room],
    queryFn: ({ pageParam, signal }) => some(pageParam, 10, (cursor) => read(api.GET("/v1/files/attachments", { params: { query: { unit, room, limit: 50, ...(cursor && { cursor }) } }, signal }))),
    initialPageParam: null as string | null,
    getNextPageParam: (last, _all, _at, been) => { const next = last.payload?.next_cursor ?? null; return been.includes(next) ? null : next; },
  }),
  attachment: (id: string) => queryOptions({ queryKey: ["attachments", "one", id], queryFn: () => read(api.GET("/v1/files/attachments/{id}", { params: { path: { id } } })) }),
  file: (id: string) => queryOptions({ queryKey: ["files", id], queryFn: () => read(api.GET("/v1/files/exports/{id}", { params: { path: { id } } })) }),
  /** The apps that act for the one who asks. No notice tells of a new one, so they are read again whenever the page is looked at. */
  clients: queryOptions({ queryKey: ["clients"], queryFn: () => read(api.GET("/v1/management/client-sign-ins")), refetchOnWindowFocus: "always" }),
  /** Their passkeys and their authenticator app. */
  proofs: queryOptions({ queryKey: ["proofs"], queryFn: () => read(api.GET("/v1/management/proofs")) }),
  links: queryOptions({ queryKey: ["links"], queryFn: () => read(api.GET("/v1/management/links")), refetchInterval: ({ state }) => lapses(state.data) }),
  choices: queryOptions({ queryKey: ["choices"], queryFn: socialReading }),
  /** Asked before anybody is signed in, so it waits for nobody. An app that codes are sent through may stop or come back while the page is open;
      while none works, it is asked again until one does. */
  ways: queryOptions({ queryKey: ["ways"], queryFn: ways, networkMode: "always", staleTime: 60_000, refetchInterval: ({ state }) => !!state.data?.codes_unavailable && 20_000 / pace() }),
  /** What this installation offers and allows, the same for everyone. No notice tells of a feature that is switched in the control panel, so it is read again while the page is looked at. */
  installation: queryOptions({ queryKey: ["installation"], queryFn: () => read(api.GET("/v1/system/installations")), staleTime: 60_000, refetchInterval: () => 60_000 / pace() }),
  /** Whether the one who asks may call her, and what a call is. It is another's to switch and no notice tells of that, so it is read again now and then. */
  callOffers: queryOptions({ queryKey: ["call-offers"], queryFn: () => read(api.GET("/v1/voice/call-offers")), staleTime: 60_000, refetchInterval: () => (5 * 60_000) / pace() }),
  health: queryOptions({ queryKey: ["health", "parts"], queryFn: () => read(api.GET("/v1/system/health")), refetchInterval: () => 60_000 / pace() }),
  /** What a part was in the last ninety days, which only somebody who may manage finds. */
  interruptions: (id: string) => queryOptions({ queryKey: ["health", id], queryFn: () => read(api.GET("/v1/system/health/{id}/interruptions", { params: { path: { id } } })), refetchInterval: () => (4 * 60_000) / pace() }),
  places: queryOptions({ queryKey: ["managed", "places"], queryFn: places }),
  others: queryOptions({ queryKey: ["managed", "panel", "instances"], queryFn: () => import("./panel").then((m) => m.others()) }),
  /** How this installation is set up. Only whoever looks after the primary unit finds it. */
  setup: queryOptions({ queryKey: ["managed", "setup"], queryFn: () => read(api.GET("/v1/system/setups")), refetchInterval: () => 60_000 / pace() }),
  standing: (place: string) => queryOptions({ queryKey: ["managed", "standing", place], queryFn: () => standing(place) }),
  keepers: (within: string, rooms: boolean) => queryOptions({ queryKey: ["managed", "keepers", within, rooms], queryFn: () => keepers(within, rooms) }),
  holders: (within: string, named = "") => infiniteQueryOptions({
    queryKey: ["managed", "holders", within, named],
    queryFn: ({ pageParam }) => holders(within, named, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  }),
  managedPeople: (within: string, named = "") => infiniteQueryOptions({
    queryKey: ["managed", "people", within, named],
    queryFn: ({ pageParam }) => people(within, named, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  }),
  managedChanges: (within: string, person: string) => infiniteQueryOptions({
    queryKey: ["managed", "changes", within, person],
    queryFn: ({ pageParam }) => changes(within, person, pageParam),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.payload?.next_cursor ?? null,
  }),
};
