import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Cable, ChartNoAxesColumn, Gauge, ListChecks, MessagesSquare, Server, SlidersHorizontal, UsersRound, type LucideIcon } from "lucide-react";
import { useEffect, type ReactNode } from "react";
import { Unserved } from "../api/client";
import type { Place } from "../api/managed";
import { panel, type InstanceAction } from "../api/panel";
import { q } from "../api/queries";
import { Reaching } from "../shell/icons";
import { PAGES, type PageName } from "./names";
import { useSteady } from "./steady";

const icon = (I: LucideIcon) => <I className="i" aria-hidden="true" />;
export const ICONS: Record<PageName, ReactNode> = {
  overview: icon(Gauge), people: icon(UsersRound), rooms: icon(MessagesSquare), connections: icon(Cable), behaviour: icon(SlidersHorizontal),
  activity: icon(Activity), usage: icon(ChartNoAxesColumn), health: <Reaching />, instance: icon(Server), "set-up": icon(ListChecks),
};
/** Where a page of the panel is. */
export const addressOf = (page: PageName) => (page === "overview" ? "/panel" : `/panel/${page}`);

/** The instance itself, which the contract still calls a workspace. */
const isInstance = ({ kind }: Place) => (kind as string) === "instance" || kind === "workspace";
/** What this instance is called. Until the contract carries its name it says "default" there, which is nobody's. */
export const calledOf = (places: Place[]) => places.find((p) => (p.kind as string) === "instance")?.name ?? "Nora";
const onIt = (places: Place[], action?: InstanceAction) => places.some((p) => isInstance(p) && (action ? (p.actions as string[]).includes(action) : p.actions.length > 0));

/** How she is set up. It is asked for only by somebody of whom she might tell it, and then whether she does decides what they see. What was told before is nobody's once they may not ask any more. */
export function useSetup(places: Place[]) {
  const asks = places.some((p) => (isInstance(p) || p.primary) && p.actions.length > 0), { data, error, isFetched, dataUpdatedAt } = useQuery({ ...q.setup, enabled: asks });
  return { asks, isFetched, dataUpdatedAt, data: asks ? data : undefined, error: asks ? error : null, setup: (asks && data?.payload?.items[0]) || null };
}

/** What the one who asks manages, and the pages that their actions open: null until both are known. A page that is not theirs is not named anywhere. */
export function usePages() {
  const managed = useQuery(q.places), places = managed.data?.payload?.items ?? NONE, told = useSetup(places), { setup, asks } = told;
  const holds = onIt(places), left = holds || !!setup, stepping = useSteady(useQuery({ ...panel.steps, enabled: left }));
  const steps = { data: left ? stepping.data : undefined, error: left ? stepping.error : null, isFetched: !left || stepping.isFetched, dataUpdatedAt: stepping.dataUpdatedAt };
  // A fault is no word of hers that it is not theirs. The page then says what cannot be read.
  const fails = asks && told.isFetched && !told.data && !(told.error instanceof Unserved), settings = onIt(places, "manage_settings"), keys = onIt(places, "manage_credentials");
  // Until connections and settings have actions of their own everywhere, whoever is told of them in how she is set up may see them.
  const named = settings || keys, any = holds || !!setup || fails;
  const opens: Record<PageName, boolean> = {
    overview: any, instance: any, people: places.length > 0, rooms: places.length > 0, health: places.length > 0,
    connections: keys || !!setup?.connections.length || (fails && !named), behaviour: settings || !!setup?.features.length || (fails && !named), activity: settings, usage: settings,
    "set-up": !!steps.data?.payload?.items.some((s) => s.state === "open"),
  };
  // One that failed and is asked again was answered before: were it waited for anew, the page that asks would come and go without end.
  const known = managed.isFetched && (!asks || told.isFetched);
  // What was read by a right that is gone is not kept either.
  const client = useQueryClient(), gone = !known ? "" : [!asks && "setup", !left && "steps", !opens.connections && "connections", !opens.behaviour && !settings && "settings", !settings && "layers", ...(settings ? [] : ["passes", "acts", "changed", "usage", "counts"])].filter(Boolean).join();
  useEffect(() => { for (const what of gone.split(",")) if (what) client.removeQueries({ queryKey: what === "setup" ? q.setup.queryKey : ["managed", "panel", what] }); }, [client, gone]);
  return { managed, places, told, setup, steps, left, pages: known ? PAGES.filter((page) => opens[page]) : null };
}
const NONE: never[] = [];
