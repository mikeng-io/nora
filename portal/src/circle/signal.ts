// Where people are comes from the read of positions and nothing else. The record of a day says how it went,
// and it is only followed up to what this read supports: past it, someone was last seen and is nowhere.
import { useQuery, useQueryClient, type QueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import type { Schemas } from "../api/client";
import type { LngLat, Person } from "../api/proposed";
import { DAYS, q } from "../api/queries";
import { nowMs, pace } from "../now";
import { nameOf } from "../shell/people";
import { useLater } from "../shell/calm";
import { store } from "../shell/store";
import { still } from "../thread/pace";
import { dateOf, startOf } from "./moment";
import { placeAt, point, type Heard, type Live, type Track } from "./movement";
import { amid, playing, start, step, take, usually, type Play } from "./play";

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

/** How often positions are asked for, whether or not Nora has told of a new one. */
const ASK = 30_000;
/** Three answers missed in a row: what was last heard no longer says where anyone is. */
const LATE = 3 * ASK;
/** The sample's clock runs fast; a busy page is still given this long to hear. */
const LEAST = 10_000;
/** How long after an answer nothing new is remarkable. */
export const patience = () => Math.max(LATE, LEAST * pace());

/** The newest position of somebody who shares, with the stay it is in. That read says once for everyone that a stay could not be told. */
function newestOf({ sharing, position, place, since, since_at_least }: Schemas["PositionItem"], { from }: Schemas["positions.list"]): Heard | null {
  if (sharing !== "sharing" || !position) return null;
  const stay = since ? { since: Date.parse(since), atLeast: since_at_least === true } : from.failed?.includes("presence.stays") ? undefined : null;
  return { at: Date.parse(position.taken_at), place: point(position.coordinate), stale: position.stale, driving: position.driving === true, where: place ? { id: place.id ?? null, name: place.name } : null, stay };
}

export type Sharer = { person: Person; newest: Heard | null };
/** Everyone in the read of positions, with what their sharing is and a word for a name that Nora cannot tell. Null until the first answer. */
export function usePeople() {
  const { data, error, isPending, errorUpdateCount } = useQuery(q.positions);
  const people = useMemo(() => data ? (data.payload?.items ?? []).map((p): Sharer & { sharing: Sharing } => ({ person: { id: p.person.id, name: nameOf(p.person, true) }, sharing: p.sharing, newest: newestOf(p, data) })) : null, [data]);
  // One that failed and is asked again is not a first wait, so no shape comes back for it.
  return { people, error, isPending: isPending && !errorUpdateCount, complete: data?.payload?.complete !== false };
}

/** Asks for positions. Mounted once, beside every page. */
export function useSignalRead() {
  const { data, isError, dataUpdatedAt, errorUpdateCount } = useQuery({ ...q.positions, ...useLater(), refetchInterval: () => ASK / pace() });
  const late = useLate(dataUpdatedAt);
  // While a first answer is asked for again, the last failure still stands.
  const failed = isError || (!data && errorUpdateCount > 0);
  useEffect(() => {
    const items = data?.payload?.items ?? [];
    signal.set({
      down: failed || late ? (data ? Date.parse(data.when) : nowMs()) : null,
      heard: new Map(items.flatMap((p) => { const newest = newestOf(p, data!); return newest ? [[p.person.id, newest] as const] : []; })),
      sharing: data ? new Map(items.map((p) => [p.person.id, p.sharing])) : null,
      complete: data?.payload?.complete !== false,
    });
  }, [data, failed, late]);
  useEffect(() => () => signal.set(QUIET), []);
  useDaysAgain(data);
}

/**
 * No notice is sent for the record of a day, so today's is read again once somebody has been heard anew. A day
 * gone by stays as it is, unless somebody began or ended sharing: then they are on all of them, or on none.
 */
function useDaysAgain(data: Schemas["positions.list"] | undefined) {
  const client = useQueryClient(), was = useRef<[string, string] | null>(null);
  const again = useMemo(() => daysAgain(client), [client]);
  useEffect(() => again.end, [again]);
  useEffect(() => {
    if (!data) return;
    const items = (data.payload?.items ?? []).filter((p) => p.sharing === "sharing");
    const now: [string, string] = [items.map((p) => p.person.id).sort().join(), items.map((p) => p.position?.taken_at).join()];
    const [who, when] = was.current ?? now;
    was.current = now;
    if (who !== now[0]) again.read(DAYS);
    else if (when !== now[1]) again.read([...DAYS, dateOf(0)]);
  }, [data, again]);
}

/** Every line of the day comes with each read, and the record runs an hour behind anyway. */
const GAP = 60_000;
/** Reads days again: at once, and then no more than once in a while. What changes meanwhile waits for the next time and is never let go of. */
export function daysAgain(client: QueryClient) {
  let last = -Infinity, owed: string[] | null = null, timer: ReturnType<typeof setTimeout> | undefined;
  const soon = () => { timer ??= setTimeout(go, Math.max(0, last + GAP / pace() - Date.now())); };
  const go = () => {
    const queryKey = owed!;
    [timer, last] = [undefined, Date.now()];
    // A read that is going on would be cancelled by another, and may have been answered before the change: it is left to end, and made once more later.
    if (client.isFetching({ queryKey, type: "active" })) return soon();
    owed = null;
    void client.invalidateQueries({ queryKey });
  };
  return {
    read(queryKey: string[]) { owed = owed === DAYS ? DAYS : queryKey; soon(); },
    end() { clearTimeout(timer); timer = undefined; },
  };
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

/** What is played of each person, for every page alike, and how old a position had become when the next was there, the last times that somebody moved. */
const plays = new Map<string, Play>();
let waits: number[] = [];
const LEARNED = 12;
// Of whoever shares no more nothing is kept.
signal.subscribe(() => { for (const id of plays.keys()) if (!signal.get().heard.has(id)) plays.delete(id); });
/** So many metres are more than a position wavers. */
const MOVED = 40;

/** Where to draw someone now: on their way to their newest position, or at it where nothing is to move or their signal has gone. Nowhere without one. */
export function whereNow(track: Track, now: number): Live | null {
  const { down, heard } = signal.get(), id = track.person.id, last = heard.get(id);
  if (down !== null || !last) return null;
  if (last.stale || still()) return (plays.delete(id), { at: last.place, moment: last.at, ahead: null });
  const was = plays.get(id) ?? start(last, now), next = take(was, last, now), { run } = next.way;
  if (next !== was && run.length > 1 && run.at(-1)! - run.at(-2)! > MOVED) waits = [...waits, now - was.way.at.at(-1)!].slice(-LEARNED);
  const play = step(next, now, amid(next, plays.values(), usually(waits)));
  plays.set(id, play);
  return playing(play);
}

/** Where someone was at a moment, as far as it is known. */
export const whereAt = (track: Track, ms: number): LngLat | null =>
  (placed(track.person.id, ms) ? placeAt(track, Math.min(ms, knownUntil(track.person.id))) : null);
