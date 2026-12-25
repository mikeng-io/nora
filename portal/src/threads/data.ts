import { infiniteQueryOptions, queryOptions, useQueries, useQuery, type QueryClient, type UseQueryResult } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useRef } from "react";
import { api, every, read, type Schemas, type ThreadItem } from "../api/client";
import { after, q } from "../api/queries";
import { keepUnits, knownUnits } from "../api/units";
import { called } from "./called";

/** A group somebody is in. Its name is empty while the rooms are read again. */
export type Unit = { id: string; name: string };

/** The units the person may view, each once, by the name Nora gives it. */
export const unitsOf = (rooms: { unit: string; unit_name: string }[]): Unit[] => [...new Map(rooms.map((r) => [r.unit, r.unit_name]))].map(([id, name]) => ({ id, name }));

/** The units a page stands on, and whether they are all of them (`complete`). The rooms are let go of with anything that is lost, so while they are read again (`again`) the units
    stay by their ids and without a name: what somebody is doing on the page goes on, and a unit that is gone goes with the answer. */
export function useUnits(): { units: Unit[]; again: boolean; answered: boolean; complete: boolean; error: unknown } {
  const { data, error, isPending } = useQuery(q.rooms), last = useRef<{ units: Unit[]; complete: boolean }>(null);
  last.current ??= { units: knownUnits().map((id) => ({ id, name: "" })), complete: true };
  const read = useMemo(() => data && unitsOf(data.payload?.items ?? []), [data]);
  if (read) last.current = { units: read.map(({ id }) => ({ id, name: "" })), complete: data?.payload?.complete !== false };
  useEffect(() => { if (read && data?.payload?.complete !== false) keepUnits(read.map((u) => u.id)); }, [read, data]);
  const units = read ?? (isPending ? last.current.units : []);
  return { units, again: !read && units.length > 0, answered: !!read, complete: last.current.complete, error };
}

/** Whether Nora can be asked about a thread or a row of a unit: in the room of one person she reads what is of the primary unit alone. Nothing is said against it where the rooms do not tell. */
export function useAsks(): (of: { unit?: string | null }) => boolean {
  const rooms = useQuery(q.rooms).data?.payload?.items;
  return useCallback(({ unit }) => rooms?.find((r) => r.unit === unit)?.unit_primary !== false, [rooms]);
}

export const threadsQuery = (unit: string) =>
  infiniteQueryOptions({
    queryKey: ["threads", unit],
    queryFn: ({ pageParam }) =>
      read(
        api.GET("/v1/graph/threads", {
          params: { query: pageParam ? { unit, cursor: pageParam } : { unit } },
        }),
      ),
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.payload?.next_cursor ?? undefined,
  });

export const allThreads = (unit: string) =>
  queryOptions({
    queryKey: ["threads", unit, "all"],
    queryFn: () => every((cursor) => read(api.GET("/v1/graph/threads", { params: { query: { unit, ...after(cursor) } } }))),
  });

const together = (reads: UseQueryResult<Schemas["threads.list"]>[]) => ({
  items: reads.flatMap((r) => r.data?.payload?.items ?? []),
  error: reads.find((r) => r.error)?.error ?? null,
  all: reads.every((r) => r.data),
  partly: reads.some((r) => r.data?.payload?.complete === false),
});

/** Every open thread the viewer may see. `all` says whether each of their units has answered, `partly` that some could not be read. */
export function useThreads(): { items: ThreadItem[]; error: unknown; all: boolean; partly: boolean } {
  const { units, again, answered, error: unread } = useUnits();
  const { items, error, all, partly } = useQueries({ queries: units.map((u) => allThreads(u.id)), combine: together });
  return { items, error: unread ?? error, all: (answered || again) && all, partly };
}

export const threadQuery = (id: string) =>
  queryOptions({
    queryKey: ["thread", id],
    queryFn: () => read(api.GET("/v1/graph/threads/{id}", { params: { path: { id } } })),
  });

/** A thread as the list last showed it, so its title is on screen before its own read answers. */
export function listedThread(client: QueryClient, id: string): ThreadItem | undefined {
  type Page = { payload: { items: ThreadItem[] } | null };
  return client.getQueriesData<Page | { pages: Page[] }>({ queryKey: ["threads"] })
    .flatMap(([, data]) => (!data ? [] : "pages" in data ? data.pages : [data]))
    .flatMap((page) => page.payload?.items ?? []).find((th) => th.id === id);
}

/** Every open thread that some list has shown already, each once, for a page that would else have nothing to say until its own read answers. */
export function listedThreads(client: QueryClient): ThreadItem[] {
  type Page = { payload: { items: ThreadItem[] } | null };
  const pages = client.getQueriesData<Page | { pages: Page[] }>({ queryKey: ["threads"] }).flatMap(([, data]) => (!data ? [] : "pages" in data ? data.pages : [data]));
  return [...new Map(pages.flatMap((page) => page.payload?.items ?? []).map((th) => [th.id, th])).values()];
}

/** Rows in the order of time, and last those that have none. */
export function inTime<T>(rows: T[], at: (row: T) => string | null): T[] {
  const ms = (row: T) => Date.parse(at(row) ?? "") || Infinity;
  return [...rows].sort((a, b) => ms(a) - ms(b) || 0);
}

/** What Nora does next in a thread, soonest first: the steps that serve it, and with `own` the thread itself, which may be due too.
    Nora gives a time that has passed where none follows; what was due then is still to be done, but no longer at that time. */
export function stepsOf({ id, next, next_delivery_at }: Pick<ThreadItem, "id" | "next" | "next_delivery_at">, now: number) {
  const ahead = (at: string | null) => (at && Date.parse(at) > now ? at : null);
  return inTime([
    ...(next_delivery_at ? [{ id, text: null, note: null, at: ahead(next_delivery_at), own: true, thread: null }] : []),
    ...next.map((s) => ({ id: s.id, text: called(s), note: s.text, at: ahead(s.next_delivery_at), own: false, thread: s.thread ?? null })),
  ], (s) => s.at);
}

/** What Nora does at a time still to come, soonest first, across these threads. */
export function stepsAhead(threads: ThreadItem[], now: number) {
  return threads
    .flatMap((thread) => stepsOf(thread, now).flatMap((s) => (s.at ? [{ id: s.id, text: s.own ? called(thread) : s.text, thread, ms: Date.parse(s.at) }] : [])))
    .sort((a, b) => a.ms - b.ms);
}

/** A view-transition name for one thread's title, shared by the list and the thread. */
export function titleName(id: string): string {
  return `title-${id.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
}
