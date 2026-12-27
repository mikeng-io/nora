// A call as she lives it. The line tells the page only a few things: somebody began to speak or stopped, she was cut off, a look
// began or ended, her sound is here. This turns each into a mood, a gesture and words in her mind. What draws her (scene.ts) comes
// after the call has begun, and not at all where nothing may move; the mood is told all the same.
import { meantBy, type GestureName } from "./gestures";
import type { Outcome } from "../messages";

export type Mood = "awake" | "listening" | "thinking" | "speaking";
/** What her body and her mind can be told. */
export type Stage = {
  gesture: (name: GestureName, side?: number, wait?: number) => void;
  /** Ends the gesture she is at and those that were to come. */
  drop: () => void;
  close: () => void;
  seek: (words: string[]) => void;
  found: (words: string[]) => void;
  take: () => void;
  letGo: () => void;
};

/** In seconds: how long the words of a look are shown at least, and those of what she found; how long a gesture keeps the next one waiting;
    and how long she thinks before she is taken to have nothing to say. */
const LOOKS = 1.5, STANDS = 1.3, APART = 1, THINKS = 9;

export type Conduct = ReturnType<typeof conduct>;
/** `show` is told her mood whenever it changes, and whether she is looking something up. */
export function conduct(show: (mood: Mood, seeking: boolean) => void, clock = () => performance.now() / 1_000) {
  let stage: Stage | null = null, here = false, mood: Mood = "awake", since = clock(), seeking = false, found = 0;
  /** When each look began that has not ended. */
  const looks = new Map<string, number>();
  let later: { at: number; work: () => void }[] = [];
  let line = { id: "", read: 0, used: 0 }, plan: { at: number; name: GestureName; side: number }[] = [], moved = -Infinity, side = 1;

  const set = (next: Mood) => { if (mood !== next) since = clock(); mood = next; show(mood, seeking && mood !== "speaking"); };
  const letGo = () => { stage?.letGo(); seeking = false; found = 0; later = []; };

  return {
    get mood() { return mood; },
    get seeking() { return seeking; },
    /** Gives her a body. It opens from a bud, and greets where she is on the line already. */
    on(next: Stage | null) { stage = next; stage?.close(); if (here) stage?.gesture("wave", 1, 1.9); },
    /** She is on the line. */
    opened() { here = true; stage?.gesture("wave", 1, 0.4); },
    speaking(on: boolean) {
      if (!on) {
        if (mood !== "listening") return;
        stage?.gesture("nod");
        return set("thinking");
      }
      const over = mood === "speaking";
      stage?.drop();
      if (over) stage?.gesture("yield");
      plan = [];
      letGo();
      set("listening");
    },
    /** Her sound was ended before its time. */
    stopped() {
      if (mood !== "speaking") return;
      plan = [];
      stage?.drop();
      stage?.gesture("yield");
      set("awake");
    },
    /** Her words come a little before or with their sound: the gesture for a word is made at its place in what has just come. */
    line(id: string, text: string) {
      if (id !== line.id) { line = { id, read: 0, used: 0 }; moved = -Infinity; }
      const from = line.read, slow = /[㐀-鿿]/.test(text) ? 0.2 : 0.065; // seconds that a letter takes
      line.read = text.length;
      for (const g of meantBy(text, line.used)) {
        const at = clock() + Math.max(0, (g.index - from) * slow - 0.1);
        if (at - moved > APART) { plan.push({ at, name: g.name, side: (side = -side) }); moved = at; }
        line.used = Math.max(line.used, g.index + g.long);
      }
    },
    looking(id: string, words: string[]) {
      looks.set(id, clock());
      later = [];
      found = 0;
      seeking = true;
      stage?.seek(words);
      set(mood === "speaking" ? mood : "thinking");
    },
    looked(id: string, outcome: Outcome, words: string[]) {
      const began = looks.get(id);
      looks.delete(id);
      since = clock();
      // An answer can come at once. Her voice never waits for the words, but they are given time to be read.
      later.push({ at: (began ?? 0) + LOOKS, work: () => {
        if (!seeking || looks.size) return;
        if (outcome === "found" && words.length) { stage?.found(words); stage?.gesture("idea"); found = clock() + STANDS; return; }
        letGo();
        if (outcome === "nothing") stage?.gesture("shrug");
        set(mood);
      } });
    },
    /** Whether she is heard. */
    talks(on: boolean) {
      if (on) { stage?.drop(); return set("speaking"); }
      if (mood === "speaking") set(looks.size || seeking ? "thinking" : "awake");
    },
    /** Some twenty times a second. */
    tick() {
      const now = clock(), due = later.filter((l) => l.at <= now);
      later = later.filter((l) => l.at > now);
      for (const { work } of due) work();
      if (mood === "speaking") while (plan[0] && plan[0].at <= now) { const { name, side } = plan.shift()!; stage?.gesture(name, side); }
      const tired = mood === "thinking" && !looks.size && now - since > THINKS;
      if (found && now > found && (mood === "speaking" || tired)) { stage?.take(); seeking = false; found = 0; set(mood); }
      if (tired) { if (seeking) letGo(); set("awake"); }
    },
  };
}
