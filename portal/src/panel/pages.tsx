import { useQuery } from "@tanstack/react-query";
import { Activity, Cable, ChartNoAxesColumn, Gauge, ListChecks, MessagesSquare, Server, SlidersHorizontal, UsersRound, type LucideIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Unserved } from "../api/client";
import type { Place } from "../api/managed";
import { panel, type InstanceAction } from "../api/panel";
import { q } from "../api/queries";
import { Reaching } from "../shell/icons";
import { PAGES, type PageName } from "./names";

const icon = (I: LucideIcon) => <I className="i" aria-hidden="true" />;
export const ICONS: Record<PageName, ReactNode> = {
  overview: icon(Gauge), people: icon(UsersRound), rooms: icon(MessagesSquare), connections: icon(Cable), behaviour: icon(SlidersHorizontal),
  activity: icon(Activity), usage: icon(ChartNoAxesColumn), health: <Reaching />, instance: icon(Server), "set-up": icon(ListChecks),
};
/** Where a page of the panel is. */
export const addressOf = (page: PageName) => (page === "overview" ? "/panel" : `/panel/${page}`);

/** The instance itself, which the contract still calls a workspace. */
const isInstance = ({ kind }: Place) => (kind as string) === "instance" || kind === "workspace";
export const instanceOf = (places: Place[]) => places.find(isInstance);
const onIt = (places: Place[], action?: InstanceAction) => places.some((p) => isInstance(p) && (action ? (p.actions as string[]).includes(action) : p.actions.length > 0));

/** How she is set up. It is asked for only by somebody of whom she might tell it, and then whether she does decides what they see. */
export function useSetup(places: Place[]) {
  const asks = places.some((p) => (isInstance(p) || p.primary) && p.actions.length > 0), read = useQuery({ ...q.setup, enabled: asks });
  return { ...read, setup: read.data?.payload?.items[0] ?? null, asks };
}

/** What the one who asks manages, and the pages that their actions open: null until both are known. A page that is not theirs is not named anywhere. */
export function usePages() {
  const managed = useQuery(q.places), places = managed.data?.payload?.items ?? NONE, { setup, asks, isFetched, data, error } = useSetup(places);
  const holds = onIt(places), steps = useQuery({ ...panel.steps, enabled: holds || !!setup });
  // A fault is no word of hers that it is not theirs. The page then says what cannot be read.
  const told = holds || !!setup || (asks && isFetched && !data && !(error instanceof Unserved));
  const opens: Record<PageName, boolean> = {
    overview: told, instance: told, people: places.length > 0, rooms: places.length > 0, health: places.length > 0,
    // Until these have actions of their own everywhere, whoever is told of them in how she is set up may see them.
    connections: onIt(places, "manage_credentials") || !!setup?.connections.length, behaviour: onIt(places, "manage_settings") || !!setup?.features.length,
    activity: onIt(places, "manage_settings"), usage: onIt(places, "manage_settings"),
    "set-up": !!steps.data?.payload?.items.some((s) => s.state === "open"),
  };
  // One that failed and is asked again was answered before: were it waited for anew, the page that asks would come and go without end.
  const known = managed.isFetched && (!asks || isFetched);
  return { managed, places, setup, steps: steps.data?.payload?.items ?? NONE, pages: known ? PAGES.filter((page) => opens[page]) : null };
}
const NONE: never[] = [];
