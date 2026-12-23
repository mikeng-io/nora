// The sample's days on the map: a month gone, today, and three ahead. A real read ends at
// now; the sample's own day runs on, so that its people have somewhere to move to.
import { metres } from "../../circle/movement";
import { PLACES, STATIONS, WAYS } from "../../circle/sampleCity";
import { nowMs } from "../../now";
import type { components } from "../contract.gen";
import type { Answer, LngLat, MapEvent, MapPlace, Person } from "../proposed";
import { ago, people, roomRef, rooms, UNIT } from "./common";
import { quiet, sampleState } from "./state";
import { threadRoom } from "./threads";

type S = components["schemas"];
const { you, theo, mei, ravi } = people;
const LINE = ["sheungwan", "central", "admiralty", "wanchai", "causeway"];

const seeds: S["PlaceItem"][] = Object.entries(PLACES).map(([id, { name, kind = "saved" as const, people: living = [], room, saved_by, note = null, at: [longitude, latitude], radius_m }]) => ({
  id: `place-${id}`, name, kind, people: living.map((k) => people[k]), room: room ? roomRef(rooms[room]) : null, unit: room ? null : UNIT, coordinate: { latitude, longitude }, radius_m, note,
  saved_by: saved_by ? people[saved_by] : null, saved_at: saved_by ? ago(24 * 60) : null, revision: saved_by === "you" ? 1 : null,
}));
/** Every place, with what was added, renamed and removed while the page is open. */
export const samplePlaces = (): S["PlaceItem"][] => [...new Map<string, S["PlaceItem"] | null>([...seeds.map((p) => [p.id, p] as const), ...sampleState.places]).values()].filter((p) => p !== null);
export const samplePlace = (id: string): MapPlace => ({ ...seeds.find((p) => p.id === `place-${id}`)!, at: PLACES[id]!.at });

/** A way as it was heard of between two moments, and whether the phone knew that they drove. */
type Way = { heard: (from: number, to: number) => [at: number, place: LngLat][]; driving: boolean };
/** How often a phone is heard of. */
const BEAT = 30_000;
/** Ways in the order travelled; "-" walks one backwards. */
function road(by: "road" | "foot", ...ways: string[]): Way {
  const line = ways.flatMap((w) => (w[0] === "-" ? [...WAYS[w.slice(1)]!].reverse() : WAYS[w]!)), run = [0];
  for (let i = 1; i < line.length; i++) run.push(run[i - 1]! + metres(line[i - 1]!, line[i]!));
  const along = (share: number): LngLat => {
    const m = share * run.at(-1)!, i = Math.max(1, run.findIndex((r) => r >= m)), [a, b] = [line[i - 1]!, line[i]!];
    const u = (m - run[i - 1]!) / (run[i]! - run[i - 1]! || 1);
    return [a[0] + (b[0] - a[0]) * u, a[1] + (b[1] - a[1]) * u];
  };
  const heard: Way["heard"] = (from, to) => {
    const beats = Math.round((to - from) / BEAT);
    return Array.from({ length: beats + 1 }, (_, i) => [from + i * BEAT, along(i / beats)]);
  };
  return { heard, driving: by === "road" };
}
/** In the tunnel it is heard only where the train stands. */
function train(from: string, to: string): Way {
  const [a, b] = [LINE.indexOf(from), LINE.indexOf(to)], stops = a < b ? LINE.slice(a, b + 1) : LINE.slice(b, a + 1).reverse();
  return { heard: (start, end) => stops.map((n, i) => [start + ((end - start) * i) / (stops.length - 1), STATIONS[n]!.at]), driving: false };
}

/** A day as [where or how, until], in minutes from midnight. Null is a stretch nobody observed. */
type Step = [string | Way | null, number];
const night = 1440;
const DAYS: Record<number, Record<"T" | "M" | "I", Step[]>> = {
  0: {
    T: [["flat", 520], [road("foot", "flatPeak"), 565], ["peak", 725], [road("foot", "-flatPeak"), 770], ["flat", 842], [road("road", "flatKiln"), 858], ["kiln", 861], [road("foot", "kilnPier"), 876], ["pier", night]],
    M: [["studio", 525], [road("road", "studioAdmiralty", "-peakAdmiralty"), 565], ["peak", 725], [road("road", "peakAdmiralty"), 746], [train("admiralty", "sheungwan"), 760], ["pier", 838], [train("sheungwan", "causeway"), 864], ["Causeway Bay", night]],
    I: [["flat", 520], [road("foot", "flatPeak"), 565], ["peak", 725], [road("foot", "-flatPeak"), 770], ["flat", night]],
  },
  [-1]: {
    T: [["flat", 610], [road("road", "flatKiln", "kilnPier"), 650], ["pier", 790], [road("road", "-kilnPier", "-flatKiln"), 835], ["flat", 1140], [road("road", "flatKiln"), 1155], ["kiln", 1380], [road("road", "-flatKiln"), 1395], ["flat", night]],
    M: [["studio", 640], [road("road", "studioPier"), 665], ["pier", 800], [road("road", "-studioPier"), 825], ["studio", night]],
    I: [["flat", 1150], [road("foot", "flatKiln"), 1165], ["kiln", 1380], [road("foot", "-flatKiln"), 1395], ["flat", night]],
  },
  [-2]: {
    T: [["flat", 505], [road("road", "flatKiln", "kilnAdmiralty"), 540], ["office", 1090], [road("road", "-kilnAdmiralty", "-flatKiln"), 1130], ["flat", night]],
    M: [["studio", 740], [road("road", "studioAdmiralty"), 755], ["office", 820], [road("road", "-studioAdmiralty"), 835], ["studio", night]],
    I: [["flat", 530], [road("foot", "flatKiln"), 545], ["kiln", 1075], [road("foot", "-flatKiln"), 1090], ["flat", night]],
  },
  [-3]: {
    T: [["flat", 505], [road("road", "flatKiln", "kilnAdmiralty"), 540], ["office", 1090], [road("road", "-kilnAdmiralty", "-flatKiln"), 1130], ["flat", night]],
    M: [["studio", 1110], [road("road", "studioPier"), 1135], ["pier", 1280], [road("road", "-studioPier"), 1305], ["studio", night]],
    I: [["flat", 530], [road("foot", "flatKiln"), 545], ["kiln", 1075], [road("foot", "-flatKiln"), 1090], ["flat", night]],
  },
};

const MINUTE = 60_000;
/** How many days back the sample was kept. */
const KEPT = 30;

function dayStart(offset: number, now = nowMs()): number {
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + offset);
  return d.getTime();
}
const dateOf = (offset: number) => { const d = new Date(dayStart(offset)); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map((n) => String(n).padStart(2, "0")).join("-"); };
/** Which day a date is, counted from today; none for one the sample does not hold. */
const offsetOf = (date: string) => Array.from({ length: KEPT + 1 }, (_, i) => -i).find((n) => dateOf(n) === date);

/** What a day looked like. Older ones go like the last three, but for one with a gap in it, and one that was read only in part. */
const [GAP, PARTLY, UNREAD] = [-4, -5, -6];
function stepsOf(offset: number): Record<"T" | "M" | "I", Step[]> {
  if (offset >= -3) return DAYS[offset]!;
  if (offset === GAP) return { ...DAYS[-2]!, T: [["flat", 505], [road("road", "flatKiln", "kilnAdmiralty"), 540], ["office", 720], [null, 840], ["office", 1090], [road("road", "-kilnAdmiralty", "-flatKiln"), 1130], ["flat", night]] };
  return DAYS[-1 - (-offset % 3)]!;
}

const named = (key: string): S["PlaceRef"] => {
  const place = PLACES[key];
  return place ? { id: `place-${key}`, name: place.name, kind: place.kind ?? "saved" } : { id: null, name: key, kind: null };
};
const spot = (key: string): LngLat => PLACES[key]?.at ?? Object.values(STATIONS).find((s) => s.name === key)!.at;

type Span = { person: Person; from: number; to: number };
type Stayed = Span & { key: string };
type Went = Span & { ends: [string | null, string | null]; heard: { at: number; place: LngLat; driving: boolean }[] };
/** How a day goes, of which only what is over by now is ever told. */
function planned(offset: number): { stays: Stayed[]; trips: Went[] } {
  const all = { stays: [] as Stayed[], trips: [] as Went[] }, start = dayStart(offset), steps = stepsOf(offset);
  for (const [person, k] of [[theo, "T"], [mei, "M"], [you, "I"]] as const) {
    let from = 0;
    const at = (i: number) => { const what = steps[k][i]?.[0]; return typeof what === "string" ? what : null; };
    steps[k].forEach(([what, to], i) => {
      const span = { person, from: start + from * MINUTE, to: start + to * MINUTE };
      from = to;
      if (typeof what === "string") all.stays.push({ ...span, key: what });
      if (!what || typeof what === "string") return;
      const heard = what.heard(span.from, span.to).map(([at, place]) => ({ at, place, driving: what.driving }));
      // Whoever changes on the way is on one trip.
      if (typeof (steps[k][i - 1]?.[0] ?? "") === "string") all.trips.push({ ...span, ends: [at(i - 1), at(i + 1)], heard });
      else { const trip = all.trips.at(-1)!; trip.to = span.to; trip.ends[1] = at(i + 1); trip.heard.push(...heard); }
    });
  }
  return all;
}

/** Up to when each of them was heard of: to the last beat, or to when their phone was lost. */
const knownOf = (person: string) => (person === theo.id ? quiet() : null) ?? Math.floor(nowMs() / BEAT) * BEAT;
/** The newest position of somebody, and the stay it is in, be it from days ago. */
export function newestOf(person: string) {
  const until = knownOf(person), { stays, trips } = planned(0);
  const during = <T extends Span>(all: T[], at: number) => all.find((s) => s.person.id === person && s.from <= at && at < s.to);
  const stay = during(stays, until);
  if (!stay) return { ...during(trips, until)!.heard.findLast((h) => h.at <= until)!, stay: null };
  let since = stay.from;
  for (let n = -1; n > -7 && since === dayStart(n + 1); n--) {
    const before = during(planned(n).stays, since - 1);
    if (before?.key === stay.key) since = before.from;
  }
  return { at: until, place: spot(stay.key), driving: false, stay: { place: named(stay.key), since: iso(since) } };
}

/** Too short to have been together. */
const PASSING = 20 * MINUTE;
/** Who was at one place at once, told anew whenever somebody comes or goes. */
function met(stays: Stayed[]): (Omit<Stayed, "person"> & { people: Person[] })[] {
  return [...new Set(stays.map((s) => s.key))].flatMap((key) => {
    const here = stays.filter((s) => s.key === key), times = [...new Set(here.flatMap((s) => [s.from, s.to]))].sort((a, b) => a - b);
    return times.slice(1).map((to, i) => ({ key, from: times[i]!, to, people: here.filter((s) => s.from <= times[i]! && s.to >= to).map((s) => s.person) }));
  }).filter((g) => g.people.length > 1 && g.to - g.from >= PASSING);
}

type Lists = { stays: S["Stay"]; trips: S["Trip"]; "times-together": S["TimeTogether"] };
const LISTS: { [K in keyof Lists]: (day: { stays: Stayed[]; trips: Went[] }) => Lists[K][] } = {
  stays: ({ stays }) => stays.map(({ person, key, from, to }) => ({ id: `stay-${person.id}-${from}`, person, place: named(key), point: coordinate(spot(key)), since: iso(from), until: iso(to) })),
  trips: ({ trips }) => trips.map(({ person, ends, heard, from, to }) => ({
    id: `trip-${person.id}-${from}`, person, from_place: ends[0] ? named(ends[0]) : null, to_place: ends[1] ? named(ends[1]) : null, since: iso(from), until: iso(to), kind: "unknown",
    line: heard.map(({ at, place }) => ({ ...coordinate(place), taken_at: iso(at) })),
  })),
  "times-together": ({ stays }) => met(stays).map(({ key, from, to, people }) => ({ id: `met-${key}-${from}`, people, place: named(key), since: iso(from), until: iso(to) })),
};
/** One list of a day, newest first: stays up to now, and the trips that are over. Null for a day that cannot be read. */
export function sampleDay<K extends keyof Lists>(list: K, date: string | null): { items: Lists[K][]; complete: boolean } | null {
  const offset = offsetOf(date ?? dateOf(0));
  if (offset === undefined || offset === UNREAD) return null;
  const { stays, trips } = planned(offset);
  const told = { stays: stays.filter((s) => s.from < knownOf(s.person.id)).map((s) => ({ ...s, to: Math.min(s.to, knownOf(s.person.id)) })), trips: trips.filter((s) => s.to <= knownOf(s.person.id)) };
  return { items: LISTS[list](told).sort((a, b) => Date.parse(b.since) - Date.parse(a.since)), complete: offset !== PARTLY };
}

const iso = (ms: number) => new Date(ms).toISOString();
export const coordinate = ([longitude, latitude]: LngLat) => ({ longitude, latitude, accuracy_m: 20 });
const minuteOf = (offset: number, minute: number) => iso(dayStart(offset) + minute * MINUTE);

/** The sample's plans on a day, with whatever was answered while the page is open. */
function events(offset: number): MapEvent[] {
  const asked = (thread: string, by: Person, answers: [Person, Answer | null][]) => ({
    thread, by, room: Object.values(rooms).find((r) => r.id === threadRoom[thread])!.name, people: answers.map(([person, answer]) => ({ person, answer: sampleState.answers.get(`${thread}/${person.id}`) ?? answer })),
  });
  const planned: Record<number, MapEvent[]> = {
    0: [{
      ...asked("thread-football", theo, [[theo, "going"], [ravi, "going"], [you, null], [mei, "no"]]),
      title: "Football", use: "sport", date: dateOf(0), from: minuteOf(0, 1200), to: minuteOf(0, 1320), part: null, places: ["place-pitch"],
    }],
    1: [{
      ...asked("thread-print", mei, [[mei, "going"], [you, "going"], [theo, "maybe"]]),
      title: "Print night", use: "gathering", date: dateOf(1), from: minuteOf(1, 1140), to: minuteOf(1, 1320), part: null, places: ["place-studio"],
    }],
    2: [{
      ...asked("thread-boiler", theo, [[theo, "going"]]),
      title: "Boiler repair", use: "repair", date: dateOf(2), from: null, to: null, part: "morning", places: ["place-flat"],
    }],
    3: [{
      ...asked("thread-dinner", you, [[you, "going"], [theo, null], [mei, "going"], [ravi, "going"]]),
      title: "Dinner for eight", use: "food", date: dateOf(3), from: minuteOf(3, 1170), to: null, part: null, places: ["place-pier", "place-kiln"],
    }],
  };
  return planned[offset] ?? [];
}

export const sampleEvents = (): MapEvent[] => [0, 1, 2, 3].flatMap(events);

/** Where the three were together on the Peak, for an answer that points at that moment. */
export const peakMoment = () => new Date(dayStart(0) + 724 * MINUTE).toISOString();
