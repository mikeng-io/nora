// The sample's week on the map: three days gone, today, and three ahead. A real read ends at
// now; the sample's own day runs on, so that its people have somewhere to move to.
import { PLACES, STATIONS, TRACK, WAYS } from "../../circle/sampleCity";
import { nowMs } from "../../now";
import type { Answer, LngLat, MapDay, MapEvent, MapPlace, MapWeek, Person, Stay, Trip } from "../proposed";
import { people, rooms } from "./common";
import { sampleState } from "./state";
import { threadRoom } from "./threads";

const { you, theo, mei, ravi } = people;
const LINE = ["sheungwan", "central", "admiralty", "wanchai", "causeway"];

const samplePlaces: MapPlace[] = Object.entries(PLACES).map(([id, p]) => ({ id: `place-${id}`, ...p, by: p.by.map((k) => people[k as keyof typeof people]) }));
export const samplePlace = (id: string): MapPlace => samplePlaces.find((p) => p.id === `place-${id}`)!;

type Way = { by: Trip["by"]; line: LngLat[]; stations: Trip["stations"] };
/** Ways in the order travelled; "-" walks one backwards. */
function road(by: "road" | "foot", ...ways: string[]): Way {
  const line = ways.flatMap((w) => (w[0] === "-" ? [...WAYS[w.slice(1)]!].reverse() : WAYS[w]!));
  return { by, line, stations: [] };
}
function train(from: string, to: string): Way {
  const [a, b] = [LINE.indexOf(from), LINE.indexOf(to)];
  const hops = TRACK.slice(Math.min(a, b), Math.max(a, b)).map(([, , l]) => l);
  const line = a < b ? hops.flat() : hops.reverse().flatMap((l) => [...l].reverse());
  const names = a < b ? LINE.slice(a, b + 1) : LINE.slice(b, a + 1).reverse();
  return { by: "train", line, stations: names.map((n) => STATIONS[n]!) };
}

/** A day as [where or how, until], from six in the morning; minutes of the day. */
type Step = [string | Way, number];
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

const DAWN = 360;
const MINUTE = 60_000;

function dayStart(offset: number, now = nowMs()): number {
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  d.setDate(d.getDate() + offset);
  return d.getTime();
}

const placeId = (key: string) => (key in PLACES ? `place-${key}` : key);

function segments(steps: Step[], start: number): (Stay | Trip)[] {
  const iso = (minute: number) => new Date(start + minute * MINUTE).toISOString();
  let from = DAWN;
  return steps.map(([what, to], i) => {
    const span = { from: iso(from), to: iso(to) };
    from = to;
    if (typeof what === "string") return { kind: "stay", place: placeId(what), ...span };
    // Where one trip runs straight into another, they meet at the train's station.
    const end = (j: number, first: boolean) => {
      const next = steps[j]?.[0] ?? "";
      if (typeof next === "string") return placeId(next);
      return what.stations.at(first ? 0 : -1)?.name ?? next.stations.at(first ? -1 : 0)?.name ?? "";
    };
    return { kind: "trip", ...what, from_place: end(i - 1, true), to_place: end(i + 1, false), ...span };
  });
}

const iso = (offset: number, minute: number) => new Date(dayStart(offset) + minute * MINUTE).toISOString();

/** The sample's plans on a day, with whatever was added and answered while the page is open. */
function events(offset: number): MapEvent[] {
  const asked = (thread: string, by: Person, answers: [Person, Answer | null][]) => ({
    thread, by, room: Object.values(rooms).find((r) => r.id === threadRoom[thread])!.name, people: answers.map(([person, answer]) => ({ person, answer: sampleState.answers.get(`${thread}/${person.id}`) ?? answer })),
  });
  const planned: Record<number, MapEvent[]> = {
    0: [{
      ...asked("thread-football", theo, [[theo, "going"], [ravi, "going"], [you, null], [mei, "no"]]),
      title: "Football", use: "sport", from: iso(0, 1200), to: iso(0, 1320), part: null, places: ["place-pitch"],
    }],
    1: [{
      ...asked("thread-print", mei, [[mei, "going"], [you, "going"], [theo, "maybe"]]),
      title: "Print night", use: "gathering", from: iso(1, 1140), to: iso(1, 1320), part: null, places: ["place-studio"],
    }],
    2: [{
      ...asked("thread-boiler", theo, [[theo, "going"]]),
      title: "Boiler repair", use: "repair", from: null, to: null, part: "morning", places: ["place-flat"],
    }],
    3: [{
      ...asked("thread-dinner", you, [[you, "going"], [theo, null], [mei, "going"], [ravi, "going"]]),
      title: "Dinner for eight", use: "food", from: iso(3, 1170), to: null, part: null, places: ["place-pier", "place-kiln"],
    }],
  };
  const added = sampleState.events.filter((e) => dayStart(offset) <= Date.parse(e.from) && Date.parse(e.from) < dayStart(offset + 1));
  return [
    ...(planned[offset] ?? []),
    ...added.map((e): MapEvent => ({
      ...asked(e.thread, you, [[you, "going"], ...e.invited.map((id): [Person, null] => [Object.values(people).find((p) => p.id === id)!, null])]),
      title: e.title, use: "gathering", from: e.from, to: e.to, part: null, places: [e.place],
    })),
  ];
}

export function sampleWeek(): MapWeek {
  const days: MapDay[] = [-3, -2, -1, 0, 1, 2, 3].map((offset) => {
    const steps = DAYS[offset];
    return {
      date: new Date(dayStart(offset)).toISOString(),
      people: steps ? ([[theo, "T"], [mei, "M"], [you, "I"]] as const).map(([person, k]) => ({ person, segments: segments(steps[k], dayStart(offset)) })) : [],
      together: offset === 0
        ? [{ label: "Walked up the Peak", place: "place-peak", from: iso(0, 565), to: iso(0, 725), people: [theo, mei, you] }]
        : offset === -1
          ? [
              { label: "At Harbour Lane", place: "place-pier", from: iso(-1, 665), to: iso(-1, 790), people: [theo, mei] },
              { label: "At Kiln Street", place: "place-kiln", from: iso(-1, 1165), to: iso(-1, 1380), people: [theo, you] },
            ]
          : [],
      events: events(offset),
    };
  });
  return {
    places: [...samplePlaces, ...sampleState.places],
    days,
    rail: { line: TRACK.flatMap(([, , l]) => l), stations: LINE.map((n) => STATIONS[n]!) },
    guess: { place: "place-kiln", about: iso(0, 1170), why: "Where you usually go on a Sunday evening. Only you see this." },
  };
}

/** Where the three were together on the Peak, for an answer that points at that moment. */
export const peakMoment = () => new Date(dayStart(0) + 724 * MINUTE).toISOString();
