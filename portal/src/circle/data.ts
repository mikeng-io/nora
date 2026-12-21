import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import { demo } from "../api/demo";
import type { LngLat, MapDay, MapEvent, MapPlace, MapWeek } from "../api/proposed";
import { q } from "../api/queries";
import { nowMs } from "../now";
import { dayOf, MINUTE, startOf } from "./moment";
import { tracksOf, type Leg, type Track } from "./movement";

export type Week = {
  read: MapWeek;
  placeOf: (id: string) => MapPlace | undefined;
  /** A place's name; one that was never saved is named by its area. */
  nameOf: (id: string) => string;
  day: (day: number) => MapDay | undefined;
  tracks: (day: number) => Track[];
  /** What is still to come, soonest first, and the day each is on. */
  events: Coming[];
};
export type Coming = { event: MapEvent; day: number };

/** When an event begins; one known only as in the morning counts from nine. */
export const beginsAt = ({ event, day }: Coming) => (event.from ? Date.parse(event.from) : startOf(day) + 9 * 60 * MINUTE);

export function useWeek(): Week | null {
  const read = useQuery(q.week).data?.payload;
  return useMemo(() => {
    if (!read) return null;
    const places = new Map(read.places.map((p) => [p.id, p]));
    const at = (id: string): LngLat | null => places.get(id)?.at ?? null;
    const days = new Map(read.days.map((d) => [dayOf(Date.parse(d.date)), { day: d, tracks: tracksOf(d, at) }]));
    return {
      read,
      placeOf: (id) => places.get(id),
      nameOf: (id) => places.get(id)?.name ?? id,
      day: (n) => days.get(n)?.day,
      tracks: (n) => days.get(n)?.tracks ?? [],
      events: [0, 1, 2, 3].flatMap((n) => (days.get(n)?.day.events ?? []).map((event) => ({ event, day: n })))
        .sort((a, b) => beginsAt(a) - beginsAt(b)),
    };
  }, [read]);
}

/** The legs known by now, so nothing on the page runs ahead of the day. */
export const known = (track: Track): Leg[] => track.legs.filter((l) => l.from <= nowMs());

/** Whose signal the sample has cut, and since when. */
const LOSES_SIGNAL = "person-theo";
let lostAt: number | null = null;
demo.signalLost.subscribe(() => { lostAt = demo.signalLost.get() ? nowMs() : null; });
export const lostSince = (person: string): number | null => (person === LOSES_SIGNAL ? lostAt : null);
