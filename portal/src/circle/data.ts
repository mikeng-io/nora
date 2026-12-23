// The one place where all that lies on the map meets: positions, places, each day's stays and trips, and
// events. Each is read by itself, so one that is late, fails or has no route leaves the others standing.
import { useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import { Unserved } from "../api/client";
import { sampled } from "../api/demo";
import type { Guess, LngLat, MapEvent, MapPlace, Person, Rail, Read, Stay, Together, Trip, Whole } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { dateOf, dayOfDate, MINUTE, startOf, useToday } from "./moment";
import { metres, REACH, tracksOf, type Leg, type Track } from "./movement";
import { knownUntil, lived, usePeople } from "./signal";

/** How it stands with a part of the map: still to come, there, there in part, not to be read, or without a route. */
export type Part = "waits" | "whole" | "partly" | "unread" | "unserved";
/** A time some people were at one place together. */
export type Met = { id: string; place: string | null; name: string | null; from: number; to: number; people: Person[] };
export type Day = { part: Part; tracks: Track[]; together: Met[] };
export type Coming = { event: MapEvent; day: number };

export type Week = {
  read: { places: MapPlace[]; rail: Rail | null; guess: Guess | null };
  places: Part;
  coming: Part;
  /** Why parts of it cannot be read, by what is missing: of a day, whether all of it or some, and which day. */
  failed: { what: "places" | "events" | "day" | "dayPart"; day?: number; error: unknown }[];
  placeOf: (id: string) => MapPlace | undefined;
  /** A place's name, and none until the places are read. One the viewer may not see is given by its name alone. */
  nameOf: (id: string) => string | null;
  /** The place kept whose ground a point lies on. */
  placeAt: (at: LngLat) => MapPlace | undefined;
  day: (day: number) => Day;
  /** Each person on a day. Today that is everyone who shares, whether or not anything of their day is recorded. */
  tracks: (day: number) => Track[];
  /** What is still to come, soonest first, and the day each is on. */
  events: Coming[];
};

/** When an event begins; one known only as in the morning counts from nine. */
export const beginsAt = ({ event, day }: Coming) => (event.from ? Date.parse(event.from) : startOf(day) + 9 * 60 * MINUTE);

type Reads = {
  places: MapPlace[]; events: MapEvent[]; rail: Rail | null; guess: Guess | null;
  days: ({ date: string; part: Part; stays: Stay[]; trips: Trip[]; together: Together[] })[];
};
const PARTS = { places: "whole", coming: "whole", failed: [] } satisfies Pick<Week, "places" | "coming" | "failed">;
const NO_DAY: Day = { part: "waits", tracks: [], together: [] };

/**
 * What was read, for those known to share now, whatever day it is: when someone stops, or it cannot be told,
 * their days and routes go with them. Until it is known who shares (`sharers` null) a day is as it was read.
 */
export function weekOf(read: Reads, sharers: Person[] | null, parts: Pick<Week, "places" | "coming" | "failed"> = PARTS): Week {
  const shares = (p: Person) => !sharers || sharers.some((s) => s.id === p.id);
  const places = new Map(read.places.map((p) => [p.id, p]));
  const placeOf = (id: string) => places.get(id);
  const days = new Map(read.days.map((d): [string, Day] => [d.date, {
    part: d.part,
    tracks: tracksOf(d.stays.filter((s) => shares(s.person)), d.trips.filter((s) => shares(s.person)), placeOf),
    together: d.together.map((g) => ({ id: g.id, place: g.place?.id ?? null, name: g.place?.name ?? null, from: Date.parse(g.since), to: Date.parse(g.until), people: g.people.filter(shares) }))
      .filter((g) => g.people.length > 1).sort((a, b) => a.from - b.from),
  }]));
  let now: { date: string; tracks: Track[] } | null = null;
  const everyone = (date: string): Track[] => {
    if (now?.date !== date) {
      const own = days.get(date)?.tracks ?? [];
      now = { date, tracks: sharers ? sharers.map((person) => own.find((tr) => tr.person.id === person.id) ?? { person, legs: [] }) : own };
    }
    return now.tracks;
  };
  return {
    ...parts,
    read: { places: read.places, rail: read.rail, guess: read.guess },
    placeOf,
    nameOf: (id) => places.get(id)?.name ?? (parts.places === "whole" ? id : null),
    placeAt: (at) => read.places.map((p) => ({ p, away: metres(p.at, at) })).filter(({ p, away }) => away <= (p.radius_m ?? REACH)).sort((a, b) => a.away - b.away)[0]?.p,
    day: (n) => days.get(dateOf(n)) ?? NO_DAY,
    tracks: (n) => (n === 0 ? everyone(dateOf(0)) : days.get(dateOf(n))?.tracks ?? []),
    events: read.events.map((event) => ({ event, day: dayOfDate(event.date) })).filter((c) => c.day >= 0).sort((a, b) => beginsAt(a) - beginsAt(b)),
  };
}

type Answer<T> = Pick<UseQueryResult<Read<T>>, "data" | "error">;
// Whoever connects one of these to its route lets it wait too: until then the build that asks Nora leaves it out from the first moment.
const partOf = ({ data, error }: Answer<unknown>): Part =>
  data ? ((data.payload as { complete?: boolean } | null)?.complete === false ? "partly" : "whole") : error ? (error instanceof Unserved ? "unserved" : "unread") : sampled ? "waits" : "unserved";
/** A day stands on its stays and its trips. One of them alone is a day in part. */
const dayPart = (stays: Part, trips: Part): Part => (stays === trips ? stays : [stays, trips].includes("waits") ? "waits" : "partly");
const items = <T,>({ data }: Answer<Whole<T>>): T[] => data?.payload?.items ?? [];

type DayRead = [Answer<Whole<Stay>>, Answer<Whole<Trip>>, Answer<Whole<Together>>];
const three = (all: Answer<unknown>[]) => all.map(({ data, error }) => ({ data, error }));

/** What lies on the map, with today and the `others` of the days that the page shows. */
export function useWeek(...others: number[]): Week {
  const today = useToday();
  const { people } = usePeople();
  const [places, events, rail, guess] = [useQuery(q.mapPlaces), useQuery(q.mapEvents), useQuery(q.rail), useQuery(q.guess)];
  const dates = [...new Set([today, ...others.filter((n) => n < 0).map(dateOf)])];
  const read = useQueries({ queries: dates.flatMap((date) => [q.stays(date), q.trips(date), q.together(date)] as never[]), combine: three }) as Answer<unknown>[];
  const key = dates.join();
  return useMemo(() => {
    const days = key.split(",").map((date, i) => {
      const [stays, trips, together] = read.slice(i * 3, i * 3 + 3) as DayRead;
      return { date, part: dayPart(partOf(stays), partOf(trips)), stays: items(stays), trips: items(trips), together: items(together), error: [stays, trips, together].find((r) => !r.data && r.error && !(r.error instanceof Unserved))?.error };
    });
    const failed = [
      { what: "places" as const, error: places.error }, { what: "events" as const, error: events.error },
      ...days.map((d) => ({ what: d.part === "unread" ? "day" as const : "dayPart" as const, day: dayOfDate(d.date), error: d.error })),
    ].filter(({ error }) => error && !(error instanceof Unserved));
    return weekOf(
      { places: items(places), events: items(events), rail: rail.data?.payload ?? null, guess: guess.data?.payload ?? null, days },
      people?.filter((p) => p.sharing === "sharing").map((p) => p.person) ?? null,
      { places: partOf(places), coming: partOf(events), failed },
    );
  }, [read, key, people, places.data, places.error, events.data, events.error, rail.data, guess.data]); // eslint-disable-line react-hooks/exhaustive-deps
}

/** Those seen together, as far as the positions of each of them reach: all of it, or up to when the first of them was last seen. */
export function knownTogether({ together }: Pick<Day, "together">) {
  return together.flatMap((g) => {
    const known = (ms: number) => g.people.filter((p) => knownUntil(p.id) >= ms);
    const people = known(g.to).length > 1 ? known(g.to) : known(g.from + 1);
    return people.length > 1 ? [{ ...g, people, until: Math.min(...people.map((p) => knownUntil(p.id))) }] : [];
  });
}
/** Where they were together, or who, where the place has no name for the viewer. */
export const metAt = (week: Week, g: Met, names: (people: Person[]) => string) => {
  const place = (g.place && week.placeOf(g.place)?.name) ?? g.name;
  return place ? t("circle.togetherAt", { place }) : names(g.people);
};

/** The legs known by now, so nothing on the page runs ahead of what was seen. */
export const known = (track: Track): Leg[] => lived(track).legs.filter((l) => l.from <= knownUntil(track.person.id));
