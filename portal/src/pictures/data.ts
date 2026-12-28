import { infiniteQueryOptions, queryOptions, useQuery } from "@tanstack/react-query";
import { api, read, type Schemas } from "../api/client";
import { q } from "../api/queries";
import { inLanguage } from "../i18n";
import { now } from "../now";

/** Whether there is a page of the pictures, as it was switched in the control panel. Undefined until that is known, and where Nora cannot tell there is none. */
export function useGallery(): boolean | undefined {
  // Asked again after it failed, a read is pending once more: that it was answered before still counts.
  const { data, isFetched } = useQuery(q.installation);
  return !data && !isFetched ? undefined : !!data?.payload?.items[0]?.features?.includes("gallery");
}

export type Item = Schemas["MediaItem"];
/** What the page shows, as its address holds it. The words somebody looks for stay out of it. */
export type Choosing = { [k in "unit" | "person" | "month" | "open"]?: string | undefined };

const MONTH = /^\d{4}-(0[1-9]|1[0-2])$/;
export const choosingOf = (s: Record<string, unknown>): Choosing =>
  Object.fromEntries((["unit", "person", "month", "open"] as const).map((k) => [k, typeof s[k] === "string" && s[k] && (k !== "month" || MONTH.test(s[k])) ? s[k] : undefined]));

const firstOf = (month: string, more = 0) => { const [y, m] = month.split("-").map(Number); return new Date(y!, m! - 1 + more, 1); };
const written = (d: Date) => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}`;
/** This month and those before it, newest first. */
export const monthsBack = (many: number): string[] => Array.from({ length: many }, (_, i) => written(new Date(now().getFullYear(), now().getMonth() - i, 1)));
const named = inLanguage((l) => new Intl.DateTimeFormat(l, { month: "long", year: "numeric" }));
export const monthName = (month: string) => named().format(firstOf(month));

/** The month in which a picture was posted, by the viewer's own clock. */
export const monthOf = (i: Item) => written(new Date(i.shared_at));

/** One run of pictures for each month in which some were posted, in the order they came. */
export function byMonth(items: Item[]): [month: string, Item[]][] {
  const all: [string, Item[]][] = [];
  for (const i of items) {
    const month = monthOf(i);
    if (all.at(-1)?.[0] === month) all.at(-1)![1].push(i); else all.push([month, [i]]);
  }
  return all;
}

/** How wide a picture is for its height. One that nobody has measured stands upright, as most posts do; one that is very long is cut. */
export const ratioOf = ({ width, height }: Pick<Item, "width" | "height">) => (width && height ? Math.min(2.2, Math.max(0.6, width / height)) : 0.8);

/** A video's length as minutes and seconds. */
export const lasts = (seconds: number) => { const all = Math.max(1, Math.round(seconds)); return `${Math.floor(all / 60)}:${String(all % 60).padStart(2, "0")}`; };

/** As many words as Nora looks for at once (`_WORDS_MOST` in gallery_api.py), told apart as she does. */
export const WORDS_MOST = 12;
export const wordsOf = (text: string) => text.split(/[\s\0\x1c-\x1f\x85]+/).filter(Boolean);

/** The pictures of a unit, newest first, some at a time. */
export const picturesQuery = ({ unit, person = "", month = "", words = "" }: { unit: string; person?: string | undefined; month?: string | undefined; words?: string }) => {
  const some: { unit: string; limit: number; person?: string; since?: string; until?: string } = { unit, limit: 30 };
  if (person) some.person = person;
  if (month) [some.since, some.until] = [firstOf(month).toISOString(), firstOf(month, 1).toISOString()];
  return infiniteQueryOptions({
    queryKey: ["pictures", unit, person, month, words],
    queryFn: async ({ pageParam: cursor }) => {
      if (!words) return read(api.GET("/v1/files/media", { params: { query: { ...some, ...(cursor ? { cursor } : {}) } } }));
      const { payload, ...found } = await read(api.POST("/v1/files/queries", { body: { collection: "media", words, person: null, room: null, since: null, until: null, ...some, cursor } }));
      return { ...found, payload: payload && { ...payload, items: payload.items.filter((i) => "shared_at" in i) } };
    },
    initialPageParam: null as string | null,
    getNextPageParam: (last) => last.payload?.next_cursor ?? undefined,
  });
};

export const pictureQuery = (id: string) => queryOptions({ queryKey: ["pictures", "one", id], queryFn: () => read(api.GET("/v1/files/media/{id}", { params: { path: { id } } })) });
