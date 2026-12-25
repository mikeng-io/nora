// How the sample's people spent a time, summed over its own days as Nora does it.
import type { components } from "../contract.gen";
import { datesIn, sampleDay } from "./days";

type S = components["schemas"];
const seconds = (l: { since: string; until: string }) => (Date.parse(l.until) - Date.parse(l.since)) / 1000;
const sum = (all: number[]) => Math.round(all.reduce((a, b) => a + b, 0));
const longestFirst = <T,>(held: Map<string, { of: T; seconds: number }>, most: number) => [...held.values()].sort((a, b) => b.seconds - a.seconds).slice(0, most);
function add<T>(held: Map<string, { of: T; seconds: number }>, key: string, of: T, more: number) {
  held.set(key, { of, seconds: (held.get(key)?.seconds ?? 0) + more });
}
/** The middle of some times of day, told only from three days on. */
const clockTime = (m: number) => [Math.floor(m / 60), m % 60].map((n) => String(n).padStart(2, "0")).join(":");
const usual = (minutes: number[]) => (minutes.length < 3 ? null : clockTime(minutes.sort((a, b) => a - b)[minutes.length >> 1]!));
const minuteOf = (iso: string) => { const d = new Date(iso); return d.getHours() * 60 + d.getMinutes(); };

export function sampleStatistics(person: string, since: string, until: string): { read: S["Statistics"]; complete: boolean } | null {
  const mine = <T extends { person: { id: string } }>(all: T[]) => all.filter((l) => l.person.id === person);
  const dates = datesIn(since, until), complete = dates.every((date) => sampleDay("stays", date)?.complete);
  const days = dates.map((date) => ({
    date, stays: mine(sampleDay("stays", date)?.items ?? []).reverse(), trips: mine(sampleDay("trips", date)?.items ?? []),
    met: (sampleDay("times-together", date)?.items ?? []).filter((m) => m.people.some((p) => p.id === person)),
  }));
  const stays = days.flatMap((d) => d.stays), trips = days.flatMap((d) => d.trips);
  if (!stays.length) return null;
  const at = new Map<string, { of: S["PlaceRef"]; seconds: number }>(), company = new Map<string, { of: S["PersonRef"]; seconds: number }>();
  for (const s of stays) if (s.place) add(at, s.place.id ?? s.place.name, s.place, seconds(s));
  for (const m of days.flatMap((d) => d.met)) for (const p of m.people) if (p.id !== person) add(company, p.id, p, seconds(m));
  const isHome = (s: S["Stay"]) => s.place?.kind === "home", home = stays.some(isHome);
  // A night is one stay, though each day has its own half of it.
  const whole = stays.reduce<S["Stay"][]>((all, s) => { const last = all.at(-1); return last && last.until === s.since && last.place?.name === s.place?.name ? [...all.slice(0, -1), { ...last, until: s.until }] : [...all, s]; }, []);
  const longest = whole.reduce((a, b) => (seconds(b) > seconds(a) ? b : a));
  const hours = (place: S["PlaceRef"]) => {
    const there = days.map((d) => d.stays.filter((s) => s.place?.name === place.name)).filter((all) => all.length), out = place.kind === "home";
    const [came, left] = [there.map((all) => all[out ? all.length - 1 : 0]!.since), there.map((all) => all[out ? 0 : all.length - 1]!.until)];
    const real = (all: string[]) => usual(all.map(minuteOf).filter((m) => m > 0));
    return { arrival: real(came), departure: real(left) };
  };
  return { complete, read: {
    person: stays[0]!.person, since, until,
    places: longestFirst(at, 5).map(({ of, seconds }) => ({ place: of, seconds: Math.round(seconds), ...hours(of) })),
    home_seconds: home ? sum(stays.filter(isHome).map(seconds)) : null, away_seconds: sum(stays.filter((s) => !isHome(s)).map(seconds)),
    trips: trips.length, travel_seconds: sum(trips.map(seconds)),
    days: days.map(({ date, stays, trips }) => ({ date, home_seconds: home ? sum(stays.filter(isHome).map(seconds)) : null, away_seconds: sum(stays.filter((s) => !isHome(s)).map(seconds)), travel_seconds: sum(trips.map(seconds)) })),
    longest: { place: longest.place, since: longest.since, until: longest.until },
    company: longestFirst(company, 3).map(({ of, seconds }) => ({ person: of, seconds: Math.round(seconds) })),
  } };
}
