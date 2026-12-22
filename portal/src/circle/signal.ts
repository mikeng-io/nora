// How far each person's movements are known, from the read of where people are now. Nothing on the
// page says more than this: past it, someone was last seen and is nowhere.
import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { q } from "../api/queries";
import { nowMs, pace } from "../now";
import { store } from "../shell/store";
import { FIX } from "./movement";

type Heard = { at: number; stale: boolean };
type Signal = {
  /** Since when nobody's position could be read. */
  down: number | null;
  /** When each person's newest position was taken; one marked stale is the last there is. */
  heard: ReadonlyMap<string, Heard>;
  /** Those who do not share, and those whose sharing cannot be told. */
  hidden: ReadonlySet<string>;
  unsure: ReadonlySet<string>;
};
const QUIET: Signal = { down: null, heard: new Map(), hidden: new Set(), unsure: new Set() };
export const signal = store(QUIET);
/** Three positions missed in a row: what was last heard no longer says where anyone is. */
const LATE = 3 * FIX;
/** The sample's clock runs fast; a busy page is still given this long to hear. */
const LEAST = 10_000;

/** Asks as often as a position can arrive. Mounted once, beside every page. */
export function useSignalRead() {
  const read = useQuery({ ...q.positions, refetchInterval: () => FIX / pace() });
  const { data, isError, dataUpdatedAt } = read;
  const late = useLate(dataUpdatedAt);
  useEffect(() => {
    const items = data?.payload?.items ?? [];
    signal.set({
      down: isError || late ? (data ? Date.parse(data.when) : nowMs()) : null,
      heard: new Map(items.flatMap((p) => (p.position ? [[p.person_id, { at: Date.parse(p.position.taken_at), stale: p.position.stale }] as const] : []))),
      hidden: new Set(items.filter((p) => p.sharing === "not_sharing").map((p) => p.person_id)),
      unsure: new Set(items.filter((p) => p.sharing === "unavailable").map((p) => p.person_id)),
    });
  }, [data, isError, late]);
}

/** Whether too long has passed since a read answered, for whatever reason: with no network it fails without an error. */
function useLate(answered: number): boolean {
  const [opened] = useState(Date.now);
  const [late, setLate] = useState(false);
  useEffect(() => {
    // By the clock rather than one long timer, which would sleep when the device does.
    const look = () => setLate(Date.now() - (answered || opened) > Math.max(LEAST, LATE / pace()));
    look();
    const timer = setInterval(look, 1000);
    return () => clearInterval(timer);
  }, [answered, opened]);
  return late;
}

/** When someone was last seen, once their signal has gone. */
export function lostSince(person: string): number | null {
  const heard = signal.get().heard.get(person);
  return heard?.stale ? heard.at : null;
}

/** Whether someone's position now is there to be shown at all. */
export function placed(person: string): boolean {
  const { down, hidden, unsure } = signal.get();
  return down === null && !hidden.has(person) && !unsure.has(person);
}

/** Up to when it is known where someone was. */
export const knownUntil = (person: string): number => Math.min(nowMs(), signal.get().down ?? Infinity, lostSince(person) ?? Infinity);
