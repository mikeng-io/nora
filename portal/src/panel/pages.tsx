import { useQuery, useQueryClient } from "@tanstack/react-query";
import { Activity, Cable, ChartNoAxesColumn, Gauge, ListChecks, MessagesSquare, Server, SlidersHorizontal, UsersRound, type LucideIcon } from "lucide-react";
import { useEffect, type ReactNode } from "react";
import { Unserved } from "../api/client";
import type { Place } from "../api/managed";
import { panel, WHOSE, type Whose } from "../api/panel";
import { q } from "../api/queries";
import { holdsEverything } from "../manage/access";
import { Reaching } from "../shell/icons";
import { PAGES, type PageName } from "./names";
import { useSteadyRead } from "./steady";

const icon = (I: LucideIcon) => <I className="i" aria-hidden="true" />;
export const ICONS: Record<PageName, ReactNode> = {
  overview: icon(Gauge), people: icon(UsersRound), rooms: icon(MessagesSquare), connections: icon(Cable), behaviour: icon(SlidersHorizontal),
  "audit-log": icon(Activity), usage: icon(ChartNoAxesColumn), health: <Reaching />, instance: icon(Server), "set-up": icon(ListChecks),
};
/** Where a page of the panel is. */
export const addressOf = (page: PageName) => (page === "overview" ? "/panel" : `/panel/${page}`);
/** Where one step of the first set-up is. An address has hyphens where a step's id has a low line. */
export const addressOfStep = (id: string) => `/panel/set-up/${id.replace("_", "-")}`;

/** The instance itself, the one top of all places. */
const isInstance = ({ kind }: Place) => kind === "instance";
/** What this instance is called, where somebody named it. */
export const calledOf = (places: Place[]) => places.find(isInstance)?.name ?? "Nora";
/** Whether something may be done on the whole of it. */
export const onIt = (places: Place[], action?: Place["actions"][number]) => places.some((p) => isInstance(p) && (action ? p.actions.includes(action) : p.actions.length > 0));

/** How she is set up. It is asked for only by somebody of whom she might tell it, and then whether she does decides what they see. What was told before is nobody's once they may not ask any more. */
export function useSetup(places: Place[]) {
  const asks = places.some((p) => (isInstance(p) || p.primary) && p.actions.length > 0), { data, error, isFetched, dataUpdatedAt } = useQuery({ ...q.setup, enabled: asks });
  return { asks, isFetched, dataUpdatedAt, /** Whether her accounts and keys are told to them, and whether a first account is theirs to choose. */ keys: onIt(places, "manage_credentials"), everything: holdsEverything(places), data: asks ? data : undefined, error: asks ? error : null, setup: (asks && data?.payload?.items[0]) || null };
}

/** Which changes of her they are told. */
export const whoseChanges = (places: Place[]): Whose | null => { const keys = onIt(places, "manage_credentials"); return onIt(places, "manage_settings") ? (keys ? "both" : "settings") : keys ? "connections" : null; };
/** What is read by the right to the settings: all of the panel but these, so that a new one is not forgotten here. */
const OF_SETTINGS = Object.keys(panel).filter((what) => !["connections", "steps", "changed", "change"].includes(what));
/** What the one who asks manages, and the pages that their actions open: null until both are known. A page that is not theirs is not named anywhere. */
export function usePages() {
  const managed = useQuery(q.places), places = managed.data?.payload?.items ?? NONE, told = useSetup(places), { setup, asks } = told;
  // Her set-up is told to whoever manages anything of the whole of her.
  const holds = onIt(places), stepping = useSteadyRead(useQuery({ ...panel.steps, enabled: holds }));
  const steps = { data: holds ? stepping.data : undefined, error: holds ? stepping.error : null, isFetched: !holds || stepping.isFetched, dataUpdatedAt: stepping.dataUpdatedAt };
  // A fault is no word of hers that it is not theirs. The page then says what cannot be read.
  const fails = asks && told.isFetched && !told.data && !(told.error instanceof Unserved), settings = onIt(places, "manage_settings"), keys = onIt(places, "manage_credentials");
  // Until connections and settings have actions of their own everywhere, whoever is told of them in how she is set up may see them.
  const named = settings || keys, any = holds || !!setup || fails;
  const opens: Record<PageName, boolean> = {
    overview: any, instance: any, people: places.length > 0, rooms: places.length > 0, health: places.length > 0,
    connections: keys || !!setup?.connections.length || (fails && !named), behaviour: settings || !!setup?.features.length || (fails && !named), "audit-log": settings || keys, usage: settings,
    "set-up": !!steps.data?.payload?.items.some((s) => s.state === "open"),
  };
  // One that failed and is asked again was answered before: were it waited for anew, the page that asks would come and go without end.
  const known = managed.isFetched && (!asks || told.isFetched);
  // What was read by a right that is gone is not kept either.
  const client = useQueryClient(), whose = whoseChanges(places), gone = !known ? "" : [!asks && "setup", !holds && "steps", !holds && "instances", !keys && "connections", ...(settings ? [] : OF_SETTINGS), ...WHOSE.filter((of) => of !== whose).flatMap((of) => [`changed/${of}`, `change/${of}`])].filter(Boolean).join();
  useEffect(() => { for (const what of gone.split(",")) if (what) client.removeQueries({ queryKey: what === "setup" ? q.setup.queryKey : ["managed", "panel", ...what.split("/")] }); }, [client, gone]);
  return { managed, places, told, setup, steps, holds, pages: known ? PAGES.filter((page) => opens[page]) : null };
}
const NONE: never[] = [];
