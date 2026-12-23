import type { ThreadItem } from "../api/client";
import type { MapPlace } from "../api/proposed";
import { useWeek } from "../circle/data";
import { eventOf, placesOf } from "./event";

/** Where a thread will take place, as far as the viewer may see it on the map: more than one while that is open. */
export function useThreadPlaces(thread: ThreadItem | undefined): MapPlace[] {
  const week = useWeek(), event = thread ? eventOf(thread) : null;
  return event ? placesOf(event).flatMap((id) => week.placeOf(id) ?? []) : [];
}

/** Where the map opens for a thread at these places: its event while that is still to come there, and after that the place. */
export function useOnMap(thread: string, places: MapPlace[]) {
  const coming = useWeek().events.some((c) => c.event.thread === thread);
  return coming ? { event: thread } : { place: places[0]?.id };
}
