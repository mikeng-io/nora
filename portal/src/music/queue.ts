// The rules of a group's music: one device plays, everyone adds, and it goes on by itself.
// They know nothing of the page or the network, so whoever holds the music runs the same ones.

export type Person = { id: string; name: string };
/** A song somebody could add. `track` is what the audio is asked for by. */
export type Found = { track: string; title: string; by: string | null; seconds: number };
/** A song that was added. Nobody added the one Nora picks when nothing else is waiting. */
export type Song = Found & { id: string; added_by: Person | null };

type Held = {
  /** Grows with every change, so an answer that was overtaken on its way can be told. */
  turn: number;
  now: { song: Song; at: number; as_of: number; paused: boolean } | null;
  next: Song[];
  before: Song[];
  player: { device: string; person: Person; heard: number } | null;
};
export type { Held as HeldMusic };

/** The music as a page reads it. `at` is where the song is at the moment of the answer, in seconds. */
export type Music = {
  turn: number;
  now: { song: Song; at: number; paused: boolean } | null;
  next: Song[];
  before: Song[];
  /** The device that plays. `quiet` when it has not been heard from; one that is paused has nothing to say. */
  player: { device: string; person: Person; quiet: boolean } | null;
};

export type Do =
  /** `id` is chosen by whoever adds, so adding twice adds once. */
  | { do: "add"; id: string; found: Found }
  /** Goes on from this song, because it ended or somebody skipped it. Two people who skip at once skip one song. */
  | { do: "past"; song: string }
  /** `device` when it was done on the device that plays: told late, it is nothing to the one that plays by then. */
  | { do: "pause"; device?: string } | { do: "resume"; device?: string }
  | { do: "sooner"; song: string } | { do: "remove"; song: string }
  | { do: "play_here"; device: string } | { do: "stop_here"; device: string }
  /** The device that plays says where it is, every few seconds. */
  | { do: "heard"; device: string; song: string; at: number };

/** How long the device that plays may be silent before the others are told. */
const PATIENCE = 12_000;
const KEPT = 100;

export const silent = (now: number): Held => ({ turn: now, now: null, next: [], before: [], player: null });

const lastHeard = (s: Held) => Math.max(s.player?.heard ?? 0, s.now?.as_of ?? 0);

/** Where the song is: it moves only while a device plays it, and no further than that device was heard. */
function reached(s: Held, now: number): number {
  if (!s.now) return 0;
  const { at, as_of, paused, song } = s.now;
  if (paused || !s.player) return at;
  return Math.min(song.seconds, at + Math.max(0, Math.min(now, lastHeard(s) + PATIENCE) - as_of) / 1000);
}

export function view(s: Held, now: number): Music {
  return {
    turn: s.turn, next: s.next, before: s.before,
    now: s.now && { song: s.now.song, at: reached(s, now), paused: s.now.paused },
    player: s.player && { device: s.player.device, person: s.player.person, quiet: !s.now?.paused && now - lastHeard(s) > PATIENCE },
  };
}

/** Nobody has added what comes after this song, so something like it is wanted. */
export const wantsMore = (s: Held) => !!s.now && s.next.length === 0;
/** Puts a pick of Nora's at the end, unless somebody has added a song since it was looked for. */
export const pick = (s: Held, found: Found, id: string, now: number): Held =>
  wantsMore(s) ? { ...s, turn: later(s, now), next: [{ ...found, id, added_by: null }] } : s;

const later = (s: Held, now: number) => Math.max(s.turn + 1, now);
const begin = (song: Song, now: number) => ({ song, at: 0, as_of: now, paused: false });

export function step(was: Held, d: Do, who: Person, now: number): Held {
  const s: Held = { ...was, turn: later(was, now) };
  const known = (id: string) => s.now?.song.id === id || [...s.next, ...s.before].some((x) => x.id === id);
  if ((d.do === "pause" || d.do === "resume") && d.device && d.device !== s.player?.device) return was;
  switch (d.do) {
    case "add": {
      if (known(d.id)) return was;
      const song: Song = { ...d.found, id: d.id, added_by: who };
      if (!s.now) return { ...s, now: begin(song, now) };
      // After every song a person chose, and before what Nora picked, unless somebody moved her pick up.
      return { ...s, next: s.next.toSpliced(s.next.findLastIndex((x) => x.added_by) + 1, 0, song) };
    }
    case "past": {
      if (s.now?.song.id !== d.song) return was;
      const [first, ...rest] = s.next;
      return { ...s, now: first ? begin(first, now) : null, next: rest, before: [s.now.song, ...s.before].slice(0, KEPT) };
    }
    case "pause":
      return s.now && !s.now.paused ? { ...s, now: { ...s.now, at: reached(was, now), as_of: now, paused: true } } : was;
    case "resume":
      return s.now?.paused ? { ...s, now: { ...s.now, as_of: now, paused: false } } : was;
    case "sooner": {
      const song = s.next.find((x) => x.id === d.song);
      return song ? { ...s, next: [song, ...s.next.filter((x) => x !== song)] } : was;
    }
    case "remove":
      return s.next.some((x) => x.id === d.song) ? { ...s, next: s.next.filter((x) => x.id !== d.song) } : was;
    case "play_here":
      return { ...s, player: { device: d.device, person: who, heard: now }, now: s.now && { ...s.now, at: reached(was, now), as_of: now, paused: false } };
    case "stop_here":
      return s.player?.device === d.device ? { ...s, player: null, now: s.now && { ...s.now, at: reached(was, now), as_of: now } } : was;
    case "heard":
      if (s.player?.device !== d.device) return was;
      return { ...s, player: { ...s.player, heard: now }, now: s.now?.song.id === d.song && !s.now.paused ? { ...s.now, at: d.at, as_of: now } : s.now };
  }
}
