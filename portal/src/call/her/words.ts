// The words in her mind. While she looks something up, words of that look come together out of the net's light; she goes from one to
// the next, and those that hold what she found stay lit until she says it. Only what Nora gave the page is ever shown.

/** A word made ready to be drawn: how wide it is where its capitals are one high. What draws it hangs on to it (petals.ts). */
export type Cut = { wide: number };
export type Word<C extends Cut = Cut> = {
  text: string; cut: C; wide: number; tall: number; x: number; y: number; z: number;
  /** Seconds since it began to come, to go out, and to fly into the flower; below zero it still waits. */
  in: number; gone: number; take: number;
  /** How much she looks at it now, 0 to 1. */
  look: number;
  found: boolean; seen: boolean;
};
/** What is in sight round her: so far to each side, from low to high; `aside` is a corner at the top right that something else has. */
export type Room = { w: number; low: number; high: number; aside: [left: number, bottom: number] | null };

export type Words<C extends Cut = Cut> = ReturnType<typeof makeWords<C>>;
export function makeWords<C extends Cut>(cut: (text: string) => C, luck = Math.random) {
  const out: Word<C>[] = [];
  /** A free place beside her, or above and below her on a tall screen. */
  const place = (wide: number, tall: number, room: Room) => {
    for (let tries = 0; tries < 500; tries++) {
      const loose = tries > 250, x = (luck() * 2 - 1) * (room.w * 0.94 - wide / 2), y = room.low + tall / 2 + luck() * (room.high - room.low - tall);
      const beside = Math.max(0, Math.abs(x) - wide / 2), over = Math.max(0, Math.abs(y) - tall / 2);
      if (Math.hypot(beside, over) < (loose ? 1 : 1.16)) continue;
      if (room.aside && x + wide / 2 > room.aside[0] && y + tall / 2 > room.aside[1]) continue;
      if (out.every((o) => o.gone || Math.abs(o.x - x) > (o.wide + wide) / 2 + 0.07 || Math.abs(o.y - y) > (o.tall + tall) / 2 + (loose ? 0.03 : 0.09))) return [x, y] as const;
    }
    return null;
  };
  const add = (text: string, room: Room, wait: number, found = false) => {
    const made = cut(text), tall = Math.min((found ? 0.105 : 0.062 + 0.03 * luck()) * (room.w < 1.5 ? 0.95 : 1), (room.w * 1.7) / made.wide), wide = made.wide * tall;
    const at = place(wide, tall, room);
    if (!at) return null;
    const word: Word<C> = { text, cut: made, wide, tall, x: at[0], y: at[1], z: luck() * 0.5 - 0.3, in: -wait, look: 0, found, gone: 0, take: 0, seen: false };
    out.push(word);
    return word;
  };
  let on = false, stay = 0, now: Word<C> | null = null;
  const words = {
    out,
    /** The word she is at. */
    get now() { return now && !now.gone && !now.take ? now : null; },
    /** Whether words of what she found wait to be said. */
    get answered() { return out.some((o) => o.found && !o.take && !o.gone); },
    /** She begins to look. */
    seek(list: string[], room: Room) {
      words.drop();
      on = true;
      stay = 0.75;
      list.forEach((text, k) => add(text, room, k * 0.085));
    },
    /** What she found lights up, and the rest goes out. */
    found(list: string[], room: Room) {
      for (const o of out) if (!list.includes(o.text)) o.gone ||= 1e-3;
      list.forEach((text, k) => {
        const o = out.find((q) => q.text === text && !q.gone) ?? add(text, room, k * 0.12, true);
        if (o) { o.found = true; o.in = Math.max(o.in, -0.1); }
      });
      on = false;
      now = out.find((o) => o.found && !o.gone) ?? null;
      stay = 0.5;
    },
    /** She begins to say it: the words go into the flower. */
    take() {
      on = false;
      now = null;
      out.filter((o) => !o.gone).forEach((o, k) => { if (o.found) o.take ||= 1e-3 - k * 0.13; else o.gone = 1e-3; });
    },
    drop() {
      on = false;
      now = null;
      for (const o of out) if (!o.take) o.gone ||= 1e-3;
    },
    step(dt: number) {
      stay -= dt;
      const free = out.filter((o) => !o.gone && !o.take && o.in > 0.5);
      if (on && stay < 0 && free.length) {
        let left = free.filter((o) => !o.seen);
        if (!left.length) { for (const o of free) o.seen = o === now; left = free; }
        now = left[Math.floor(luck() * left.length)]!;
        now.seen = true;
        stay = 0.4 + 0.2 * luck();
      } else if (!on && now?.found && stay < 0) {
        const all = free.filter((o) => o.found);
        if (all.length) now = all[(all.indexOf(now) + 1) % all.length]!;
        stay = 0.45;
      }
      for (const o of out) {
        o.in += dt;
        o.look += ((o === now ? 1 : 0) - o.look) * Math.min(1, dt * 11);
        if (o.gone) o.gone += dt;
        if (o.take) o.take += dt;
      }
      for (let k = out.length - 1; k >= 0; k--) if (out[k]!.gone > 1.1 || out[k]!.take > 1.1) out.splice(k, 1);
    },
  };
  return words;
}
