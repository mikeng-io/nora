import { useQuery } from "@tanstack/react-query";
import { useMemo } from "react";
import type { LngLat, MapDay, MapEvent, MapPlace, MapWeek } from "../api/proposed";
import { q } from "../api/queries";
import { dayOf, MINUTE, startOf } from "./moment";
import { tracksOf, type Leg, type Track } from "./movement";
import { knownUntil, signal } from "./signal";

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
  const { sharing } = signal.use();
  const who = sharing && [...sharing].filter(([, how]) => how === "sharing").map(([person]) => person).sort().join();
  return useMemo(() => read && weekOf(read, who === null ? null : new Set(who.split(","))), [read, who]) ?? null;
}

/**
 * The week of those known to share now, whatever day it is: when someone stops, or it cannot be told, their
 * days and routes go with them. Until the first answer (`who` null) it is as it was read, and nobody is anywhere today.
 */
export function weekOf(read: MapWeek, who: ReadonlySet<string> | null): Week {
  const sharing = (p: { id: string }) => who === null || who.has(p.id);
  const seen = (d: MapDay): MapDay => ({
    ...d,
    people: d.people.filter((p) => sharing(p.person)),
    together: d.together.map((g) => ({ ...g, people: g.people.filter(sharing) })).filter((g) => g.people.length > 1),
  });
  const places = new Map(read.places.map((p) => [p.id, p]));
  const at = (id: string): LngLat | null => places.get(id)?.at ?? null;
  const days = new Map(read.days.map(seen).map((d) => [dayOf(Date.parse(d.date)), { day: d, tracks: tracksOf(d, at) }]));
  return {
    read,
    placeOf: (id) => places.get(id),
    nameOf: (id) => places.get(id)?.name ?? id,
    day: (n) => days.get(n)?.day,
    tracks: (n) => days.get(n)?.tracks ?? [],
    events: [0, 1, 2, 3].flatMap((n) => (days.get(n)?.day.events ?? []).map((event) => ({ event, day: n })))
      .sort((a, b) => beginsAt(a) - beginsAt(b)),
  };
}

/** Those seen together, as far as the positions of each of them reach: all of it, or up to when the first of them was last seen. */
export function knownTogether(day: MapDay | undefined) {
  return (day?.together ?? []).flatMap((g) => {
    const [from, to] = [Date.parse(g.from), Date.parse(g.to)];
    const known = (ms: number) => g.people.filter((p) => knownUntil(p.id) >= ms);
    const people = known(to).length > 1 ? known(to) : known(from + 1);
    return people.length > 1 ? [{ ...g, from, to, people, until: Math.min(...people.map((p) => knownUntil(p.id))) }] : [];
  });
}

/** The legs known by now, so nothing on the page runs ahead of what was seen. */
export const known = (track: Track): Leg[] => track.legs.filter((l) => l.from <= knownUntil(track.person.id));
