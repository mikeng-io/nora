import { infiniteQueryOptions, queryOptions, type QueryClient } from "@tanstack/react-query";
import { api, read } from "../api/client";
import type { ThreadItem } from "../api/pending";

export type Unit = { id: string; rooms: string[] };

export const roomsQuery = queryOptions({
  queryKey: ["rooms"],
  queryFn: () => read(api.GET("/v1/management/rooms")),
});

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

export const threadQuery = (id: string) =>
  queryOptions({
    queryKey: ["thread", id],
    queryFn: () => read(api.GET("/v1/graph/threads/{id}", { params: { path: { id } } })),
  });

/** A thread as the list last showed it, so its title is on screen before its own read answers. */
export function listedThread(client: QueryClient, id: string): ThreadItem | undefined {
  for (const [, data] of client.getQueriesData<{ pages: { payload: { items: ThreadItem[] } | null }[] }>({
    queryKey: ["threads"],
  })) {
    for (const page of data?.pages ?? []) {
      const found = page.payload?.items.find((t) => t.id === id);
      if (found) return found;
    }
  }
  return undefined;
}

/** A view-transition name for one thread's title, shared by the list and the thread. */
export function titleName(id: string): string {
  return `title-${id.replace(/[^a-zA-Z0-9_-]/g, "_")}`;
}
