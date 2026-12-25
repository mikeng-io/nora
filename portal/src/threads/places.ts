import { useQuery } from "@tanstack/react-query";
import type { ThreadItem } from "../api/client";
import { q } from "../api/queries";
import { useWeek } from "../circle/data";
import { eventOf, placesOf, type Spot } from "./event";

/** Where a thread will take place, as far as the viewer may see it on the map: more than one while that is open.
    `toCome` counts its places while the places are still read, so that what will show them can be left room. */
export function useThreadPlaces(thread: ThreadItem | undefined): { places: Spot[]; toCome: number } {
  const week = useWeek(), event = thread ? eventOf(thread) : null, ids = event ? placesOf(event) : [];
  // The page itself draws them, so they do not wait as what stands beside a page does.
  useQuery({ ...q.mapPlaces, enabled: ids.length > 0 });
  // One of two that is there first would read as settled.
  const waits = week.places === "waits" && ids.length > 0;
  return { places: event && !waits ? week.spotsOf(event) : [], toCome: waits ? ids.length : 0 };
}

/** Where the map opens for a thread at these places: its event while that is still to come there, and after that the place that was saved. Null where it would show neither. */
export function useOnMap(thread: string, places: Spot[]) {
  const coming = useWeek().events.some((c) => c.event.thread === thread);
  const saved = places.find((p) => p.saved);
  return coming ? { event: thread } : saved ? { place: saved.key } : null;
}
