// The sample's music: invented songs, played by a few lines of arithmetic, on a list that follows Nora's own rules.
import { BANDS, loudness, RATE, type Loudness } from "../../music/levels";
import { pick, silent, step, view, wantsMore, type Do, type Found, type Song } from "../../music/queue";
import type { Schemas } from "../client";
import { demo } from "../demo";
import { nothing, ok, page, people } from "./common";
import type { Picture } from "./pictures";
import { announce } from "./state";

const { you, theo, mei, ravi } = people;

const SONGS: (Found & { beat: number; root: number })[] = ([
  ["Paper Boats", "The Low Tide", 92, 110], ["Slow Tram Home", "Kiln Street", 78, 98], ["Two Umbrellas", "Marigold Hour", 104, 131],
  ["Smoke and Lemon", "The Low Tide", 116, 123], ["Harbour Lights Off", "Night Ferry", 84, 87], ["Sunday Hill", "Ten Past Four", 98, 117],
] as const).map(([title, by, beat, root], i) => ({ track: `sample-${i}`, title, by, seconds: 48, beat, root }));
const found = ({ track, title, by, seconds }: Found): Found => ({ track, title, by, seconds });

const added = (i: number, added_by: Song["added_by"], id = `song-${i}`): Song => ({ ...found(SONGS[i]!), id, added_by });
let held = { ...silent(Date.now()), now: { song: added(0, theo), at: 0, as_of: Date.now(), paused: false }, next: [added(1, mei), added(2, ravi)], before: [added(4, you), added(5, mei)] };

type List = Schemas["MusicListItem"];
type Asked = { id: string; kind: string; unit: string; subject?: string; entry?: string | null; playing?: string | null; played_seconds?: number };
/** What the last device to play here began. */
let begun = "";

const entry = ({ id, track, title, by, seconds, added_by }: Song) => ({ id, song: track, title, artist: by, seconds, picture: pictureFor(track), added_by });
function list(unit: string): List {
  const { turn, now, next, player } = view(held, Date.now());
  return { unit, revision: turn, now: now && { song: entry(now.song), played_seconds: now.at, paused: now.paused }, next: next.map(entry), player };
}

/** The same thing by the rules' own names. */
function asked({ id, kind, subject = "", entry, playing, played_seconds: at = 0 }: Asked): Do | null {
  const by = (one: string | null | undefined) => (one == null ? undefined : one === begun ? held.player?.device : "gone"), on = by(playing);
  switch (kind) {
    case "add": { const one = SONGS.find((s) => s.track === subject); return one ? { do: "add", id, found: found(one) } : null; }
    case "go_past": return { do: "past", song: subject };
    case "pause": case "resume": return { do: kind, device: on };
    case "put_next": return { do: "sooner", song: subject };
    case "remove": return { do: "remove", song: subject };
    case "play_on": begun = id; return { do: "play_here", device: subject };
    case "stop_on": return { do: "stop_here", device: subject };
    case "report": { const device = by(subject); return device ? { do: "heard", device, song: entry ?? "", at } : null; }
    default: return null;
  }
}

/** One of these songs has no picture, as happens. */
const PICTURES: Partial<Record<string, Picture>> = { "sample-0": "harbour", "sample-1": "street", "sample-2": "peak", "sample-4": "ridge", "sample-5": "trees" };
const pictureFor = (track: string) => PICTURES[track] ?? "none";
const asSong = (s: Found & { added_by?: Song["added_by"] }) => ({ picture: pictureFor(s.track), id: s.track, title: s.title, artist: s.by, seconds: s.seconds, played_at: null, added_by: s.added_by ?? null });

export const sampleMusic = {
  lists: (unit: string) => ok(page([list(unit)])),
  empty: (unit: string) => ok(page([{ unit, revision: 0, now: null, next: [], player: null } satisfies List])),
  songs: () => ok(page([...new Map(held.before.toReversed().map((s) => [s.track, asSong(s)])).values()].reverse(), "newest")),
  song(track: string) {
    const one = SONGS.find((s) => s.track === track);
    if (!one) return nothing();
    const { levels, from, to } = played(track).loudness;
    let text = "";
    for (const byte of levels) text += String.fromCharCode(byte);
    return ok({ ...asSong(one), loudness: { bands: BANDS, rate: RATE, levels: btoa(text), sounds_from: from, sounds_to: to } });
  },
  find(text: string) {
    const words = text.toLowerCase().split(/\s+/);
    return ok(page(SONGS.filter((s) => words.every((w) => `${s.title} ${s.by}`.toLowerCase().includes(w))).map(asSong)));
  },
  operate(op: Asked) {
    const d = asked(op), was = held;
    if (d) held = step(held, d, you, Date.now()) as typeof held;
    if (wantsMore(held)) {
      const recent = [held.now.song, ...held.before.slice(0, 3)].map((s) => s.track);
      held = pick(held, found(SONGS.find((s) => !recent.includes(s.track))!), crypto.randomUUID(), Date.now()) as typeof held;
    }
    if (held !== was && op.kind !== "report") announce("music");
    const outcome = d ? "complete" as const : "rejected" as const;
    return { ...ok({ id: op.id, kind: op.kind, unit: op.unit, outcome, reason: null, revision: held.turn, recorded_at: new Date().toISOString(), list: list(op.unit) }), outcome };
  },
};

/** Where an invented song's sound is. */
export const sampleSound = (track: string) => (demo.offline.get() ? "" : played(track).url);

const PER_SECOND = 22_050;
const made = new Map<string, { url: string; loudness: Loudness }>();
function played(track: string) {
  let one = made.get(track);
  if (!one) {
    const sound = compose(SONGS.find((s) => s.track === track) ?? SONGS[0]!);
    made.set(track, (one = { url: URL.createObjectURL(wav(sound)), loudness: loudness(sound, PER_SECOND) }));
  }
  return one;
}

/** A small tune: a drum, a bass, a chord and a few notes over them, different for each song and always the same for one. */
function compose({ seconds, beat, root, track }: (typeof SONGS)[number]): Float32Array<ArrayBuffer> {
  const out = new Float32Array(seconds * PER_SECOND);
  let seed = [...track].reduce((n, c) => (n * 31 + c.charCodeAt(0)) | 0, 7);
  const chance = () => ((seed = (Math.imul(seed, 1664525) + 1013904223) | 0) >>> 0) / 2 ** 32;
  const half = 30 / beat, chords = [0, 5, 7, 3], notes = [0, 3, 5, 7, 10, 12];
  const hz = (semis: number) => root * 2 ** (semis / 12);
  const note = (from: number, long: number, loud: number, wave: (t: number) => number) => {
    const first = Math.floor(from * PER_SECOND), last = Math.min(out.length, first + Math.floor(long * PER_SECOND));
    for (let i = first; i < last; i++) { const t = (i - first) / PER_SECOND; out[i]! += loud * Math.min(1, t * 200) * (1 - t / long) ** 2 * wave(t); }
  };
  const sine = (f: number) => (t: number) => Math.sin(6.2832 * f * t);
  for (let k = 0; k * half < seconds; k++) {
    const from = k * half, chord = chords[Math.floor(k / 8) % 4]!, begun = from > 8 * half;
    if (begun && k % 4 === 0) note(from, 0.24, 0.5, (t) => Math.sin(6.2832 * (52 * t + 3 * (1 - Math.exp(-t * 34)))));
    if (begun && k % 2 === 1) note(from, 0.07, 0.09, () => chance() * 2 - 1);
    if (k % 4 === 0 || chance() < 0.25) note(from, half * 2, 0.24, sine(hz(chord - 12)));
    if (k % 8 === 0) for (const n of [0, 3, 7]) note(from, half * 8, 0.07, sine(hz(chord + 12 + n)));
    if (chance() < 0.55) { const f = hz(24 + notes[Math.floor(chance() * notes.length)]!); note(from, half * 2.4, 0.11, (t) => Math.sin(6.2832 * f * t) + 0.3 * Math.sin(12.566 * f * t)); }
  }
  return out;
}

function wav(sound: Float32Array): Blob {
  const head = new DataView(new ArrayBuffer(44));
  const text = (at: number, s: string) => [...s].forEach((c, i) => head.setUint8(at + i, c.charCodeAt(0)));
  text(0, "RIFF"); head.setUint32(4, 36 + sound.length * 2, true); text(8, "WAVEfmt "); head.setUint32(16, 16, true);
  head.setUint16(20, 1, true); head.setUint16(22, 1, true); head.setUint32(24, PER_SECOND, true); head.setUint32(28, PER_SECOND * 2, true);
  head.setUint16(32, 2, true); head.setUint16(34, 16, true); text(36, "data"); head.setUint32(40, sound.length * 2, true);
  return new Blob([head, Int16Array.from(sound, (v) => Math.max(-1, Math.min(1, v)) * 32_767)], { type: "audio/wav" });
}
