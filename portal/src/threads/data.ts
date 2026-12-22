import { infiniteQueryOptions, queryOptions, useQueries, useQuery, type QueryClient, type UseQueryResult } from "@tanstack/react-query";
import { api, every, read, type Schemas, type ThreadItem } from "../api/client";
import { q } from "../api/queries";

export type Unit = { id: string; rooms: string[] };

/** The units the person may view, each named by its rooms, since a unit has no name of its own. */
export function unitsOf(rooms: { unit: string; name: string | null }[]): Unit[] {
  const byUnit = new Map<string, string[]>();
  for (const r of rooms) {
    const names = byUnit.get(r.unit) ?? [];
    if (r.name) names.push(r.name);
    byUnit.set(r.unit, names);
  }
  return [...byUnit].map(([id, names]) => ({ id, rooms: names }));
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

const allThreads = (unit: string) =>
  queryOptions({
    queryKey: ["threads", unit, "all"],
    queryFn: () => every((cursor) => read(api.GET("/v1/graph/threads", { params: { query: { unit, ...(cursor && { cursor }) } } }))),
  });

const together = (reads: UseQueryResult<Schemas["threads.list"]>[]) => ({
  items: reads.flatMap((r) => r.data?.payload?.items ?? []),
  error: reads.find((r) => r.error)?.error ?? null,
  all: reads.every((r) => r.data),
});

/** Every open thread the viewer may see. `all` says whether each of their units has answered. */
export function useThreads(): { items: ThreadItem[]; error: unknown; all: boolean } {
  const rooms = useQuery(q.rooms);
  const { items, error, all } = useQueries({ queries: unitsOf(rooms.data?.payload?.items ?? []).map((u) => allThreads(u.id)), combine: together });
  return { items, error: rooms.error ?? error, all: !!rooms.data && all };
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

/** What Nora will still do, soonest first, across these threads. */
export function stepsAhead(threads: ThreadItem[], now: number) {
  return threads
    .flatMap((thread) => thread.next.map((step) => ({ id: step.id, text: step.text, thread, ms: step.next_delivery_at ? Date.parse(step.next_delivery_at) : NaN })))
    .filter((s) => s.ms > now)
    .sort((a, b) => a.ms - b.ms);
}

/** A view-transition name for one thread's title, shared by the list and the thread. */
export function titleName(id: string): string {
  return `title-${id.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
}
