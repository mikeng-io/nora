// The sample's days on the map: a month gone, today, and three ahead. A real read ends at
// now; the sample's own day runs on, so that its people have somewhere to move to.
import { PLACES, STATIONS, TRACK, WAYS } from "../../circle/sampleCity";
import { nowMs } from "../../now";
import type { Answer, Guess, LngLat, MapEvent, MapPlace, Person, PlaceName, Rail, Stay, Together, Trip, Whole } from "../proposed";
import { people, rooms } from "./common";
import { sampleState } from "./state";
import { threadRoom } from "./threads";

const { you, theo, mei, ravi } = people;
const LINE = ["sheungwan", "central", "admiralty", "wanchai", "causeway"];

/** Only who saved a place may rename or remove it. */
const seeds: MapPlace[] = Object.entries(PLACES).map(([id, p]) => ({
  id: `place-${id}`, ...p, by: p.by.map((k) => people[k as keyof typeof people]), revision: p.kind === "saved" && p.by.includes("you") ? 1 : null,
}));
/** Every place, with what was added, renamed and removed while the page is open. */
export const samplePlaces = (): MapPlace[] => [...seeds, ...sampleState.places].filter((p) => !sampleState.removedPlaces.has(p.id)).map((p) => ({ ...p, ...sampleState.renamed.get(p.id) }));
export const samplePlace = (id: string): MapPlace => seeds.find((p) => p.id === `place-${id}`)!;

type Way = { kind: Trip["kind"]; line: LngLat[]; stations: Trip["stations"] };
/** Ways in the order travelled; "-" walks one backwards. */
function road(by: "road" | "foot", ...ways: string[]): Way {
  const line = ways.flatMap((w) => (w[0] === "-" ? [...WAYS[w.slice(1)]!].reverse() : WAYS[w]!));
  return { kind: by === "road" ? "driving" : "unknown", line, stations: [] };
}
function train(from: string, to: string): Way {
  const [a, b] = [LINE.indexOf(from), LINE.indexOf(to)];
  const hops = TRACK.slice(Math.min(a, b), Math.max(a, b)).map(([, , l]) => l);
  const line = a < b ? hops.flat() : hops.reverse().flatMap((l) => [...l].reverse());
  const names = a < b ? LINE.slice(a, b + 1) : LINE.slice(b, a + 1).reverse();
  return { kind: "train", line, stations: names.map((n) => STATIONS[n]!) };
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

const named = (key: string): PlaceName => (key in PLACES ? { id: `place-${key}`, name: PLACES[key]!.name } : { id: null, name: key });

/** One day of everybody, as stays and trips. */
function legs(offset: number): { stays: Stay[]; trips: Trip[] } {
  const all = { stays: [] as Stay[], trips: [] as Trip[] }, start = dayStart(offset), steps = stepsOf(offset);
  for (const [person, k] of [[theo, "T"], [mei, "M"], [you, "I"]] as const) {
    let from = 0;
    steps[k].forEach(([what, to], i) => {
      const span = { id: `leg-${offset}-${k}-${i}`, person, since: new Date(start + from * MINUTE).toISOString(), until: new Date(start + to * MINUTE).toISOString() };
      from = to;
      if (!what) return;
      if (typeof what === "string") {
        const at = PLACES[what]?.at;
        return all.stays.push({ ...span, place: named(what), coordinate: at ? { latitude: at[1], longitude: at[0] } : null });
      }
      // Where one trip runs straight into another, they meet at the train's station.
      const end = (j: number, first: boolean): PlaceName | null => {
        const next = steps[k][j]?.[0];
        if (typeof next === "string") return named(next);
        const station = what.stations.at(first ? 0 : -1)?.name ?? next?.stations.at(first ? -1 : 0)?.name;
        return station ? { id: null, name: station } : null;
      };
      all.trips.push({ ...span, kind: what.kind, stations: what.stations, line: what.line.map(([longitude, latitude]) => ({ latitude, longitude })), from_place: end(i - 1, true), to_place: end(i + 1, false) });
    });
  }
  return all;
}
/** A list of one day, newest first. Null for a day that cannot be read. */
function ofDay<T extends { since: string }>(date: string, give: (offset: number) => T[]): Whole<T> | null {
  const offset = offsetOf(date);
  if (offset === undefined || offset === UNREAD) return null;
  return { items: give(offset).sort((a, b) => Date.parse(b.since) - Date.parse(a.since)), complete: offset !== PARTLY };
}
export const sampleStays = (date: string) => ofDay(date, (n) => legs(n).stays);
export const sampleTrips = (date: string) => ofDay(date, (n) => legs(n).trips);
export const sampleTogether = (date: string) => ofDay(date, (n): Together[] => {
  const met = (key: string, from: number, to: number, who: Person[]): Together => ({ id: `met-${n}-${key}-${from}`, place: named(key), since: iso(n, from), until: iso(n, to), people: who });
  return n === 0 ? [met("peak", 565, 725, [theo, mei, you])] : n === -1 ? [met("pier", 665, 790, [theo, mei]), met("kiln", 1165, 1380, [theo, you])] : [];
});
export const today = () => dateOf(0);

const iso = (offset: number, minute: number) => new Date(dayStart(offset) + minute * MINUTE).toISOString();

/** The sample's plans on a day, with whatever was answered while the page is open. */
function events(offset: number): MapEvent[] {
  const asked = (thread: string, by: Person, answers: [Person, Answer | null][]) => ({
    thread, by, room: Object.values(rooms).find((r) => r.id === threadRoom[thread])!.name, people: answers.map(([person, answer]) => ({ person, answer: sampleState.answers.get(`${thread}/${person.id}`) ?? answer })),
  });
  const planned: Record<number, MapEvent[]> = {
    0: [{
      ...asked("thread-football", theo, [[theo, "going"], [ravi, "going"], [you, null], [mei, "no"]]),
      title: "Football", use: "sport", date: dateOf(0), from: iso(0, 1200), to: iso(0, 1320), part: null, places: ["place-pitch"],
    }],
    1: [{
      ...asked("thread-print", mei, [[mei, "going"], [you, "going"], [theo, "maybe"]]),
      title: "Print night", use: "gathering", date: dateOf(1), from: iso(1, 1140), to: iso(1, 1320), part: null, places: ["place-studio"],
    }],
    2: [{
      ...asked("thread-boiler", theo, [[theo, "going"]]),
      title: "Boiler repair", use: "repair", date: dateOf(2), from: null, to: null, part: "morning", places: ["place-flat"],
    }],
    3: [{
      ...asked("thread-dinner", you, [[you, "going"], [theo, null], [mei, "going"], [ravi, "going"]]),
      title: "Dinner for eight", use: "food", date: dateOf(3), from: iso(3, 1170), to: null, part: null, places: ["place-pier", "place-kiln"],
    }],
  };
  return planned[offset] ?? [];
}

export const sampleEvents = (): MapEvent[] => [0, 1, 2, 3].flatMap(events);
export const sampleRail = (): Rail => ({ line: TRACK.flatMap(([, , l]) => l), stations: LINE.map((n) => STATIONS[n]!) });
export const sampleGuess = (): Guess => ({ place: "place-kiln", about: iso(0, 1170), why: "Where you usually go on a Sunday evening. Only you see this." });

/** Where the three were together on the Peak, for an answer that points at that moment. */
export const peakMoment = () => new Date(dayStart(0) + 724 * MINUTE).toISOString();
