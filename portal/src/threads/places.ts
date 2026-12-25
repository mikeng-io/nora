import { useQuery } from "@tanstack/react-query";
import type { ThreadItem } from "../api/client";
import type { MapPlace } from "../api/proposed";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { eventOf, placesOf } from "./event";

/** Where a thread will take place, as far as the viewer may see it on the map: more than one while that is open.
    `toCome` counts its places while the places are still read, so that what will show them can be left room. */
export function useThreadPlaces(thread: ThreadItem | undefined): { places: MapPlace[]; toCome: number } {
  const week = useWeek(), event = thread ? eventOf(thread) : null, ids = event ? placesOf(event) : [];
  // The page itself draws them, so they do not wait as what stands beside a page does.
  useQuery({ ...q.mapPlaces, enabled: ids.length > 0 });
  return { places: ids.flatMap((id) => week.placeOf(id) ?? []), toCome: week.places === "waits" ? ids.length : 0 };
}

/** Where the map opens for a thread at these places: its event while that is still to come there, and after that the place. */
export function useOnMap(thread: string, places: MapPlace[]) {
  const coming = useWeek().events.some((c) => c.event.thread === thread);
  return coming ? { event: thread } : { place: places[0]?.id };
}
