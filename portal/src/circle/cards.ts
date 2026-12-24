// Where the words of the map's marks go, so that no card covers a face or another card.

export type Box = { x: number; y: number; w: number; h: number };
export const meet = (a: Box, b: Box) => Math.abs(a.x - b.x) < (a.w + b.w) / 2 && Math.abs(a.y - b.y) < (a.h + b.h) / 2;

export type Free = { left: number; top: number; right: number; bottom: number };
/** The words of one mark: where the mark is, how large its card is and how far from the mark's middle that begins. It stands clear of its `own` faces already. `sure` is shown in any case, and `was` that it was shown until now. */
export type Card = { x: number; y: number; w: number; h: number; gap: number; own: readonly Box[]; sure: boolean; was: boolean };
/** How far a card is moved sideways, and whether it stands over its mark; null where there is no room for it. */
export type Placed = { shift: number; over: boolean; box: Box } | null;

/** How far words keep from the edge of the map, and from each other. */
const RIM = 6, APART = 4;
/** So much more room than it needs a hidden card waits for, so that none flickers while the map moves. */
const SURER = 8;

/** The first card has the first choice. Each stands under its mark, or over it, and is not there where both are taken. */
export function arrange(cards: readonly Card[], faces: readonly Box[], free: Free): Placed[] {
  const taken = [...faces];
  return cards.map(({ x, y, w, h, gap, own, sure, was }) => {
    const least = free.left + w / 2 + RIM, most = free.right - w / 2 - RIM;
    const shift = (least > most ? (free.left + free.right) / 2 : Math.min(most, Math.max(least, x))) - x;
    const more = APART + (was || sure ? 0 : SURER);
    const at = (over: boolean): Box => ({ x: x + shift, y: y + (over ? -1 : 1) * (gap + h / 2), w, h });
    const fits = (b: Box) => b.y - h / 2 >= free.top && b.y + h / 2 <= free.bottom && !taken.some((o) => !own.includes(o) && meet(o, { ...b, w: w + more, h: h + more }));
    const seen = x >= free.left && x <= free.right && y >= free.top && y <= free.bottom;
    const over = [false, true].find((o) => fits(at(o)));
    if (!seen || (over === undefined && !sure)) return null;
    const box = at(over ?? false);
    taken.push(box);
    return { shift, over: over ?? false, box };
  });
}

type Unit = { ids: string[]; x: number; y: number; w: number };
/** Units that would cover each other stand side by side in one row, each on the side it is really on and all of them inside what is free. */
export function sideBySide(units: readonly Unit[], tall: number, free: Free): Unit[] {
  let rows = units.map((u) => [u]);
  const ends = (row: Unit[]) => { const w = row.reduce((sum, u) => sum + u.w, 0), x = row.reduce((sum, u) => sum + u.x, 0) / row.length; return [x - w / 2, x + w / 2] as const; };
  const touch = (a: Unit[], b: Unit[]) => { const [p, q] = [ends(a), ends(b)]; return p[0] < q[1] && q[0] < p[1] && a.some((u) => b.some((o) => Math.abs(u.y - o.y) < tall)); };
  for (let again = true; again;) {
    again = false;
    for (let i = 0; i < rows.length && !again; i++) {
      const j = rows.findIndex((row, n) => n > i && touch(rows[i]!, row));
      if (j < 0) continue;
      rows = [...rows.filter((_, n) => n !== i && n !== j), [...rows[i]!, ...rows[j]!]];
      again = true;
    }
  }
  return rows.flatMap((row) => {
    if (row.length < 2) return row;
    const [from, to] = ends(row), wide = to - from, middle = (from + to) / 2;
    const inside = middle > free.left && middle < free.right && wide < free.right - free.left;
    let x = inside ? Math.min(free.right - wide, Math.max(free.left, from)) : from;
    return [...row].sort((a, b) => a.x - b.x || (a.ids[0]! < b.ids[0]! ? -1 : 1)).map((u) => { x += u.w; return { ...u, x: x - u.w / 2 }; });
  });
}

/** How many of those farthest off may be left to the edge of the map: most of them are always in the first view. */
const LEFT_OUT = 3;
/** So much nearer the ground has to come for that to be worth it, where it does not come near enough to see its streets. */
const WORTH = 1.5;
/** Those to look at first, by `zoomOver`, which says how near the ground is with them all in view. */
export function mostOf<T>(all: readonly T[], near: number, zoomOver: (some: readonly T[]) => number, farthest: (some: readonly T[]) => T): readonly T[] {
  let some = all;
  const whole = all.length ? zoomOver(all) : near;
  for (let left = Math.floor(all.length / LEFT_OUT); left > 0 && zoomOver(some) < near; left--) { const off = some.indexOf(farthest(some)); some = some.filter((_, i) => i !== off); }
  return zoomOver(some) >= near || zoomOver(some) - whole >= WORTH ? some : all;
}
