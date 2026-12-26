// The one place where all that lies on the map meets: positions, places, each day's stays and trips, and
// events. Each is read by itself, so one that is late, fails or has no route leaves the others standing.
import { useQueries, useQuery, type UseQueryResult } from "@tanstack/react-query";
import { useMemo } from "react";
import { Unserved, type Schemas, type ThreadItem } from "../api/client";
import type { MapPlace, Person, Read, Whole } from "../api/proposed";
import { q } from "../api/queries";
import { t } from "../i18n";
import { useLater } from "../shell/calm";
import { nameOf } from "../shell/people";
import { nowMs } from "../now";
import { eventOf, type Event, type Spot } from "../threads/event";
import { atTime, dateOf, dayOf, dayOfDate, startOf, useToday } from "./moment";
import { metres, tracksOf, type Heard, type Leg, type Named, type Track } from "./movement";
import { knownUntil, usePeople, type Sharer } from "./signal";

/** How it stands with a part of the map: still to come, there, there in part, not to be read, or without a route. */
export type Part = "waits" | "whole" | "partly" | "unread" | "unserved";
/** A time some people were at one place together; `on` while they still are, and then it has no end. `since` tells when it began, where that was before today. */
export type Met = { id: string; place: string | null; name: string | null; from: number; to: number; on: boolean; since?: number; people: Person[] };
export type Day = { part: Part; tracks: Track[]; together: Met[] };
export type Coming = { event: Event; day: number };

export type Week = {
  read: { places: MapPlace[] };
  places: Part;
  coming: Part;
  /** Why parts of it cannot be read, by what is missing: of a day, whether all of it or some, and which day. */
  failed: { what: "places" | "events" | "day" | "dayPart"; day?: number; error: unknown }[];
  placeOf: (id: string) => MapPlace | undefined;
  /** Where an event lies, as far as the viewer may see it. A saved place is told by what was saved alone. */
  spotsOf: (event: Pick<Event, "places">) => Spot[];
  /** Where somebody's newest position is, as Nora says it, called what it is called now. */
  placeNow: (newest: Pick<Heard, "where">) => Named | null;
  day: (day: number) => Day;
  /** Each person on a day. Today that is everyone who shares, whether or not anything of their day is recorded. */
  tracks: (day: number) => Track[];
  /** What is still to come, soonest first, and the day each is on. */
  events: Coming[];
};

/** From which hour a part of a day counts, so that what is on it stands in order. */
const PARTS_FROM = { morning: 9, afternoon: 14, evening: 19, night: 22 };
/** When an event begins; one known only as in the morning counts from nine, and one with no hour at all from midnight. */
export const beginsAt = ({ event, day }: Coming) => (event.from ? Date.parse(event.from) : atTime(day, (event.part ? PARTS_FROM[event.part] : 0) * 60));
/** An event with the day it is on; none while no day is known. */
export const dated = (event: Event | null): Coming | null => (event?.date ? { event, day: dayOfDate(event.date) } : null);
/** Whether it is today or later, or began before and is still going on. */
export const notOver = ({ event, day }: Coming) => day >= 0 || event.overdue || (!!event.to && Date.parse(event.to) > nowMs());

type Reads = {
  places: MapPlace[]; events: ThreadItem[];
  days: ({ date: string; part: Part; stays: Schemas["Stay"][]; trips: Schemas["Trip"][]; together: Schemas["TimeTogether"][] })[];
};
const PARTS = { places: "whole", coming: "whole", failed: [] } satisfies Pick<Week, "places" | "coming" | "failed">;
const NO_DAY: Day = { part: "waits", tracks: [], together: [] };
/** Further apart than this, in metres, nobody is at one place with another. */
export const NEAR = 150;

/**
 * Today with where somebody is now. The record ends at the last position it took in, so the stay that the newest
 * one is in goes on from there; and it is told by that position alone while the record has nothing of it.
 */
function untilNow(track: Track, newest: Heard | null): Track {
  if (!newest || newest.stay === null) return track;
  const last = track.legs.at(-1);
  // They may be there still, or not.
  if (!newest.stay) return last?.kind === "stay" ? { ...track, legs: [...track.legs.slice(0, -1), { ...last, on: null }] } : track;
  const { since, atLeast } = newest.stay, { id: place = null, name = null } = newest.where ?? {}, from = Math.max(since, startOf(0));
  if (newest.at < from) return track;
  const held = track.legs.findLast((l) => l.kind === "stay" && l.from >= from);
  return { ...track, legs: [...track.legs.filter((l) => l.from < from), { kind: "stay", from, to: newest.at + 1, place, name, at: held?.at ?? newest.place, on: true, since, atLeast, ends: null, ways: [] }] };
}

/**
 * What was read, for those known to share now, whatever day it is: when someone stops, or it cannot be told,
 * their days and routes go with them. Until it is known who shares (`sharers` null) a day is as it was read.
 */
export function weekOf(read: Reads, sharers: Sharer[] | null, parts: Pick<Week, "places" | "coming" | "failed"> = PARTS): Week {
  const shares = (p: { id: string }) => !sharers || sharers.some((s) => s.person.id === p.id);
  const who = (p: Schemas["PersonRef"]): Person => sharers?.find((s) => s.person.id === p.id)?.person ?? { id: p.id, name: nameOf(p, true) };
  const rank = (tr: Track) => sharers?.findIndex((s) => s.person.id === tr.person.id) ?? 0;
  const places = new Map(read.places.map((p) => [p.id, p]));
  const placeOf = (id: string) => places.get(id);
  const days = new Map(read.days.map((d): [string, Day] => [d.date, {
    part: d.part,
    // In the order everyone has today, for a list of a day begins with whoever was last anywhere.
    tracks: tracksOf(d.stays.filter((s) => shares(s.person)), d.trips.filter((s) => shares(s.person)), who).sort((a, b) => rank(a) - rank(b)),
    together: d.together.map((g) => ({ id: g.id, place: g.place?.id ?? null, name: g.place?.name ?? null, from: Date.parse(g.since), to: Date.parse(g.until), on: false, people: g.people.filter(shares).map(who) }))
      .filter((g) => g.people.length > 1).sort((a, b) => a.from - b.from),
  }]));
  let now: { date: string; day: Day } | null = null;
  /** Today with everyone who shares, each of them up to now. */
  const today = (): Day => {
    const date = dateOf(0), read = days.get(date) ?? NO_DAY;
    if (!sharers) return read;
    if (now?.date !== date) {
      const tracks = sharers.map(({ person, newest }) => untilNow(read.tracks.find((tr) => tr.person.id === person.id) ?? { person, legs: [] }, newest));
      const there = new Map(tracks.flatMap((tr) => { const l = tr.legs.at(-1); return l?.on ? [[tr.person.id, l]] : []; }));
      /** Up to when the record has somebody in the stay that they are in now. */
      const recorded = (id: string, { from }: Leg) => read.tracks.find((tr) => tr.person.id === id)?.legs.findLast((l) => l.kind === "stay" && l.to > from)?.to ?? Infinity;
      /** Since when they are together, if they still are. What was going on at midnight began when the last of them came, and that is told of each of them. */
      // They still are if the meeting reaches into the stay that each of them is in now, all at one place, and only the end of the record ended it, not somebody else who came.
      const still = ({ people, from, to }: Met) => {
        const legs = people.flatMap((p) => there.get(p.id) ?? []);
        const goesOn = legs.length === people.length && legs.every((l) => to > l.from && metres(l.at!, legs[0]!.at!) < NEAR) && to >= Math.min(...legs.map((l, i) => recorded(people[i]!.id, l)));
        return !goesOn ? null : from > startOf(0) ? from : Math.max(...legs.map((l) => l.since ?? l.from));
      };
      const together = read.together.map((g) => { const since = still(g); return since === null ? g : { ...g, to: Infinity, on: true, since }; });
      now = { date, day: { ...read, tracks, together } };
    }
    return now.day;
  };
  const dayOn = (n: number) => (n === 0 ? today() : days.get(dateOf(n)) ?? NO_DAY);
  return {
    ...parts,
    read: { places: read.places },
    placeOf,
    spotsOf: ({ places }) => places.flatMap(({ id, name, point }, i): Spot[] => {
      const place = id ? placeOf(id) : undefined;
      if (id) return place ? [{ key: id, name: place.name, at: place.at, saved: true }] : [];
      return point ? [{ key: `${i}:${point.lng},${point.lat}`, name: name ?? t("event.unnamedPlace"), at: [point.lng, point.lat], saved: false }] : [];
    }),
    placeNow: ({ where }) => where && { id: where.id, name: (where.id && placeOf(where.id)?.name) || where.name },
    day: dayOn,
    tracks: (n) => dayOn(n).tracks,
    // What has to be done by a day takes place nowhere and at no time of it, so it is no outing.
    events: read.events.flatMap((th) => dated(eventOf(th)) ?? []).filter((c) => !c.event.due && notOver(c)).sort((a, b) => beginsAt(a) - beginsAt(b)),
  };
}

type Answer<T> = Pick<UseQueryResult<Read<T>>, "data" | "error">;
/** What no route serves yet is not waited for: the build that asks Nora leaves it out from the first moment. */
const partOf = ({ data, error }: Answer<unknown>, served = true): Part =>
  data ? ((data.payload as { complete?: boolean } | null)?.complete === false ? "partly" : "whole") : error ? (error instanceof Unserved ? "unserved" : "unread") : served ? "waits" : "unserved";
/** A day stands on its stays and its trips. One of them alone is a day in part. */
const dayPart = (stays: Part, trips: Part): Part => (stays === trips ? stays : [stays, trips].includes("waits") ? "waits" : "partly");
const items = <T,>({ data }: Answer<Whole<T>>): T[] => data?.payload?.items ?? [];

type DayRead = [Answer<Whole<Schemas["Stay"]>>, Answer<Whole<Schemas["Trip"]>>, Answer<Whole<Schemas["TimeTogether"]>>];
const three = (all: Answer<unknown>[]) => all.map(({ data, error }) => ({ data, error }));

/** What lies on the map, with the days `shown`, and of the days `visited` who stayed where. No other day is read, and where people are now needs none. */
export function useWeek(shown: readonly number[] = [], visited: readonly number[] = []): Week {
  useToday();
  const { people } = usePeople();
  // Beside a page that is not about a day they are an extra, and its own reads go first.
  const later = useLater(), when = shown.length > 0 ? {} : later;
  const [places, events] = [useQuery({ ...q.mapPlaces, ...when }), useQuery({ ...q.mapEvents, ...when })];
  const dates = [...new Set([...shown, ...visited].filter((n) => n <= 0).map(dateOf))], whole = shown.map(dateOf);
  const read = useQueries({ queries: dates.flatMap((date) => [q.stays(date), ...[q.trips(date), q.together(date)].map((more) => ({ ...more, enabled: whole.includes(date) }))] as never[]), combine: three }) as Answer<unknown>[];
  const key = dates.join(), shownKey = whole.join();
  return useMemo(() => {
    const days = key.split(",").filter(Boolean).map((date, i) => {
      const [stays, trips, together] = read.slice(i * 3, i * 3 + 3) as DayRead;
      return { date, part: shownKey.includes(date) ? dayPart(partOf(stays), partOf(trips)) : partOf(stays), stays: items(stays), trips: items(trips), together: items(together), error: [stays, trips, together].find((r) => !r.data && r.error && !(r.error instanceof Unserved))?.error };
    });
    const failed = [
      { what: "places" as const, error: places.error }, { what: "events" as const, error: events.error },
      ...days.map((d) => ({ what: d.part === "unread" ? "day" as const : "dayPart" as const, day: dayOfDate(d.date), error: d.error })),
    ].filter(({ error }) => error && !(error instanceof Unserved));
    return weekOf({ places: items(places), events: items(events), days }, people?.filter((p) => p.sharing === "sharing") ?? null, { places: partOf(places), coming: partOf(events), failed });
  }, [read, key, shownKey, people, places.data, places.error, events.data, events.error]); // eslint-disable-line react-hooks/exhaustive-deps
}

/**
 * The earliest day that can be chosen, counted from today: the first of those that Nora still keeps whole. Null
 * while nothing is read of where people are, and undefined until it is known.
 */
export function useReach(): number | null | undefined {
  const kept = useQuery(q.installation).data?.payload?.items[0]?.map_seconds;
  return kept == null ? kept : Math.min(0, dayOf(nowMs() - kept * 1000) + 1);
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
export const known = (track: Track): Leg[] => track.legs.filter((l) => l.from < knownUntil(track.person.id));
