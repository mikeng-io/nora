import type { MapDay } from "../api/proposed";
import { store } from "../shell/store";
import { knownTogether } from "./data";
import { metres, type Live } from "./movement";

/** Further apart than this, people recorded as together are drawn on their own. */
const NEAR = 150;

/**
 * Those who are together at the moment shown: recorded so, and drawn in one place. Being near each other is
 * not enough, and nobody whose signal is lost is said to be with the others still.
 */
export function bunchesAt(day: MapDay | undefined, where: ReadonlyMap<string, Live | null>, lost: (id: string) => boolean = () => false): string[][] {
  const free = new Set([...where.keys()].filter((id) => !lost(id)));
  return knownTogether(day).flatMap((g) => {
    const here = g.people.flatMap(({ id }) => {
      const s = where.get(id);
      return s && free.has(id) && s.moment >= g.from && s.moment <= g.to ? [{ id, at: s.at }] : [];
    });
    const bunch = here.filter((p) => metres(p.at, here[0]!.at) < NEAR).map((p) => p.id);
    if (bunch.length < 2) return [];
    bunch.forEach((id) => free.delete(id));
    return [bunch];
  });
}

/** The bunches on the map now, for what is drawn around them. */
export const bunches = store<string[][]>([]);
