// That somebody said they are about to write to Nora from their first chat account (docs/design/identity/linking.md, The first account).
import { queryOptions } from "@tanstack/react-query";
import { change, type Came } from "../api/change";
import type { CameFrom, OfFirst } from "../api/panel";
import { nowMs } from "../now";
import { FIRST, session } from "../shell/session";
import { attempt, store } from "../shell/store";

/** Whose it is, by which id it was asked, and until when by this device's clock. The device keeps this alone, so that a page that is loaded anew and another tab go on with it: neither where she is written to nor a code. */
export type Wait = { person: string; id: string; until: number };
const kept = () => attempt(() => {
  const it = JSON.parse(localStorage.getItem(FIRST) ?? "null") as Partial<Wait> | null;
  return typeof it?.person === "string" && typeof it.id === "string" && typeof it.until === "number" ? (it as Wait) : null;
}, null);
const wait = store<Wait | null>(kept());
export const keepWait = (next: Wait | null) => {
  attempt(() => (next ? localStorage.setItem(FIRST, JSON.stringify(next)) : localStorage.removeItem(FIRST)), undefined);
  wait.set(next);
};
addEventListener("storage", (e) => { if (e.key === FIRST || e.key === null) wait.set(kept()); });
// Whoever signs out takes it along (../shell/session.ts).
session.subscribe(() => { if (session.get().person === null) wait.set(kept()); });
/** The one of this person. */
export function useWait(person: string | null): Wait | null { const it = wait.use(); return it?.person === person ? it : null; }

/** Until when it lasts by this device's clock, whatever that shows: how long was told by hers. */
export const endOf = (until: string, told: string | undefined) => nowMs() + Date.parse(until) - (told ? Date.parse(told) : nowMs());

export type Lasts = Pick<OfFirst, "until" | "reach" | "makes_codes">;
/** What she says of it, or null where she did not. */
export const lastsOf = (came: Came | null): Lasts | null => (came?.outcome === "complete" && came.payload ? { until: null, reach: null, makes_codes: null, ...(came.payload as Partial<Lasts>) } : null);
/** Whether it still lasts, and where she can be written to. It is asked by its own id, so nothing begins by that; where she wants proof first, or can't be asked, it is null, and they ask themselves. */
export const lasting = (person: string | null, id: string | undefined) => queryOptions({
  queryKey: ["first-account", person, id], enabled: !!person && !!id, staleTime: Infinity, retry: false,
  // What she said before stays where she says nothing now.
  queryFn: async ({ client, queryKey }): Promise<Lasts | null> => lastsOf(await change(person!, { kind: "await_account" }, undefined, id)) ?? client.getQueryData<Lasts>(queryKey) ?? null,
});

/** The first account that was brought, for the page that is open to say how it is undone, or `"unknown"` where one was confirmed and nobody knows what became of it. It outlives the card that asked, for that goes as soon as the step reads as done. Each visit begins without one, so nobody reads there what was told before they came. */
export const brought = store<CameFrom | "unknown" | null>(null);
/** Whether that card is on the page, which says itself what isn't known. */
export const asks = store(false);
