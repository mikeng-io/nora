// Where people are comes from the read of positions and nothing else. The record of a day says how it went,
// and it is only followed up to what this read supports: past it, someone was last seen and is nowhere.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import type { LngLat, Person } from "../api/proposed";
import { q } from "../api/queries";
import { nowMs, pace } from "../now";
import { nameOf } from "../shell/people";
import { store } from "../shell/store";
import { MINUTE, startOf } from "./moment";
import { bears, FIX, liveAt, metres, placeAt, type Heard, type Leg, type Live, type Track } from "./movement";

type Signal = {
  /** Since when nobody's position could be read. */
  down: number | null;
  /** The newest position of each person who shares; one marked stale is the last there is. */
  heard: ReadonlyMap<string, Heard>;
  /** What each person's sharing is. Null until the first answer. */
  sharing: ReadonlyMap<string, Sharing> | null;
  /** Whether that answer names everyone there is. */
  complete: boolean;
};
type Sharing = "sharing" | "not_sharing" | "unavailable";
const QUIET: Signal = { down: null, heard: new Map(), sharing: null, complete: true };
export const signal = store(QUIET);

/** Three positions missed in a row: what was last heard no longer says where anyone is. */
const LATE = 3 * FIX;
/** The sample's clock runs fast; a busy page is still given this long to hear. */
const LEAST = 10_000;
/** How far the record of today usually runs behind: a phone at rest reports every half hour, and the day is worked out after that. */
export const LAG = 60 * MINUTE;
/** How long after a position nothing new is remarkable. */
export const patience = () => Math.max(LATE, LEAST * pace());

/** Everyone in the read of positions, with what their sharing is and a word for a name that Nora cannot tell. Null until the first answer. */
export function usePeople() {
  const { data, error, isPending } = useQuery(q.positions);
  const people = useMemo(() => data ? (data.payload?.items ?? []).map((p): { person: Person; sharing: Sharing } => ({ person: { id: p.person.id, name: nameOf(p.person) }, sharing: p.sharing })) : null, [data]);
  return { people, error, isPending, complete: data?.payload?.complete !== false };
}

/** Asks as often as a position can arrive. Mounted once, beside every page. */
export function useSignalRead() {
  const { data, isError, dataUpdatedAt, errorUpdateCount } = useQuery({ ...q.positions, refetchInterval: () => FIX / pace() });
  const late = useLate(dataUpdatedAt);
  // While a first answer is asked for again, the last failure still stands.
  const failed = isError || (!data && errorUpdateCount > 0);
  const before = useRef<ReadonlyMap<string, Heard>>(new Map());
  useEffect(() => {
    const items = data?.payload?.items ?? [];
    const heard = new Map(items.flatMap((p) => {
      if (p.sharing !== "sharing" || !p.position) return [];
      const { latitude, longitude } = p.position.coordinate;
      const newest = { at: Date.parse(p.position.taken_at), place: [longitude, latitude] as LngLat };
      const last = before.current.get(p.person.id);
      // The picture sets out from the position before, unless a stretch between them went unseen.
      const way = last?.at === newest.at ? { from: last.from, since: last.since } : { from: last && newest.at - last.at <= 2 * FIX ? { at: last.at, place: last.place } : newest, since: nowMs() };
      return [[p.person.id, { ...newest, stale: p.position.stale, driving: p.position.driving === true, ...way }] as const];
    }));
    before.current = heard;
    signal.set({
      down: failed || late ? (data ? Date.parse(data.when) : nowMs()) : null,
      heard,
      sharing: data ? new Map(items.map((p) => [p.person.id, p.sharing])) : null,
      complete: data?.payload?.complete !== false,
    });
  }, [data, failed, late]);
  useEffect(() => () => signal.set(QUIET), []);
}

/** Whether too long has passed since a read answered, for whatever reason: with no network it fails without an error. */
function useLate(answered: number): boolean {
  const [opened] = useState(Date.now);
  const [late, setLate] = useState(false);
  useEffect(() => {
    // By the clock rather than one long timer, which would sleep when the device does.
    const look = () => setLate(Date.now() - (answered || opened) > patience() / pace());
    look();
    const timer = setInterval(look, 1000);
    return () => clearInterval(timer);
  }, [answered, opened]);
  return late;
}

/** Up to when someone's movements are known: their newest position. With none, today is not known at all. */
export function knownUntil(person: string): number {
  const { down, heard } = signal.get();
  return Math.min(nowMs(), down ?? Infinity, heard.get(person)?.at ?? startOf(0));
}

/** Whether someone can be put anywhere at a moment. After their newest position they rest there, until it goes stale. */
export function placed(person: string, ms = nowMs()): boolean {
  if (ms <= knownUntil(person)) return true;
  const { down, heard } = signal.get();
  return down === null && ms <= nowMs() && heard.get(person)?.stale === false;
}

/** Whether someone may still be on a leg whose end is not known. Null when their newest position is elsewhere: they left, and nobody saw when. */
export function goesOn(person: string, l: Leg): boolean | null {
  const newest = signal.get().heard.get(person);
  return newest && !bears(l, newest.place) ? null : placed(person);
}

/** When someone was last seen, once their signal has gone. */
export function lostSince(person: string): number | null {
  const heard = signal.get().heard.get(person);
  return heard?.stale ? heard.at : null;
}

/** Whether everyone who shares can be put somewhere at a moment, so that nobody else being there can be said. */
export function allPlaced(ms: number): boolean {
  const { sharing, complete } = signal.get();
  return !!sharing && complete && [...sharing].every(([person, how]) => how === "not_sharing" || (how === "sharing" && placed(person, ms)));
}

/** Where to draw someone now: resting at their last position once their signal has gone, and nowhere without one. */
export function whereNow(track: Track, now: number): Live | null {
  const { down, heard } = signal.get();
  const last = heard.get(track.person.id);
  return down === null && last ? liveAt(track, now, last) : null;
}

/**
 * A day as far as it can be told. The record of today runs behind, so the stay it ends on goes on to the
 * newest position, if that is still at its point. A silence longer than the record's lag is one nobody saw.
 */
export function lived(track: Track): Track {
  const last = track.legs.at(-1), newest = signal.get().heard.get(track.person.id);
  if (last?.kind !== "stay" || !last.at || !newest || last.to <= startOf(0) || last.to > newest.at || newest.at - last.to > LAG || metres(last.at, newest.place) > last.reach) return track;
  return { ...track, legs: [...track.legs.slice(0, -1), { ...last, to: newest.at + 1 }] };
}

/** Where someone was at a moment, as far as it is known. */
export const whereAt = (track: Track, ms: number): LngLat | null =>
  (placed(track.person.id, ms) ? placeAt(lived(track), Math.min(ms, knownUntil(track.person.id))) : null);
