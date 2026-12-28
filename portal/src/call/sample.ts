// A whole call that is made up, for the sample: its people, what they say and what the camera shows are invented, and a hum
// stands in for her voice. It is played on the line that a real one would come on, so the page cannot tell.
import { people } from "../api/sample/common";
import { sampleSpoken } from "../api/sample/proposed";
import { HER_RATE, type FromPage, type ToPage } from "./messages";
import type { Line, Listener } from "./line";

const { you, theo, mei, ravi } = people;

/** A hum in the shape of speech, `long` seconds of it: harmonics of a voice under two moving formants, in syllables. */
function hum(long: number): Int16Array<ArrayBuffer> {
  const out = new Int16Array(Math.round(long * HER_RATE));
  let phase = 0;
  for (let i = 0; i < out.length; i++) {
    const t = i / HER_RATE, near = (f: number, c: number, w: number) => Math.exp(-(((f - c) / w) ** 2));
    const pitch = 205 + 24 * Math.sin(t * 2.3) + 10 * Math.sin(t * 7.1), low = 520 + 210 * Math.sin(t * 5.3), high = 1_700 + 500 * Math.sin(t * 4.1 + 1);
    const say = Math.max(0, Math.sin(t * 13.5 + 1.6 * Math.sin(t * 2.1))) ** 0.6 * Math.min(1, t * 12, (long - t) * 12);
    phase += (2 * Math.PI * pitch) / HER_RATE;
    let v = 0;
    for (let h = 1; h <= 14; h++) v += Math.sin(phase * h) * (0.12 + near(pitch * h, low, 260) + 0.6 * near(pitch * h, high, 420)) / h ** 0.6;
    out[i] = Math.max(-1, Math.min(1, v * say * 0.14)) * 32_767;
  }
  return out;
}

class Over extends Error {}

export function sampleLine(to: Listener): Line {
  let on = true, n = 0, seen: ReturnType<typeof setTimeout>[] = [], stayed: (() => void) | null = null;
  const waits = new Set<() => void>();
  const tell = (message: ToPage) => { if (on) to.message(message); };
  const wait = async (seconds: number) => {
    await new Promise<void>((go) => { const done = () => { clearTimeout(timer); waits.delete(done); go(); }, timer = setTimeout(done, seconds * 1_000); waits.add(done); });
    if (!on) throw new Over();
  };
  const id = () => `sample-${++n}`;

  /** Says something in words that come one after another, with the hum of her voice where it is she. `until`: she is cut off after that share of it. */
  const say = async (by: "person" | "nora", text: string, until = 1) => {
    const line = id(), words = text.split(" "), long = Math.max(1.2, text.length * 0.062), most = Math.ceil(words.length * until), piece = long / words.length;
    const sound = by === "nora" ? hum(long) : null, each = sound ? Math.floor(sound.length / words.length) : 0;
    if (by === "person") { tell({ type: "speaking", on: true }); await wait(0.4); }
    for (let k = 1; k <= most; k++) {
      tell({ type: "line", id: line, by, text: words.slice(0, k).join(" "), state: "open" });
      if (sound && on) to.sound(sound.slice((k - 1) * each, k * each).buffer);
      await wait(piece);
    }
    const cut = until < 1, said = words.slice(0, most).join(" ");
    if (cut) tell({ type: "stop" });
    tell({ type: "line", id: line, by, text: said, state: cut ? "cut_off" : "settled" });
    if (by === "person") tell({ type: "speaking", on: false });
    sampleSpoken(by, said, cut ? "cut_off" : "settled");
    await wait(cut ? 0.1 : 0.7);
  };
  const look = async (words: string[], outcome: "found" | "nothing" | "unavailable", found: string[], seconds: number) => {
    const look = id();
    await wait(0.5);
    tell({ type: "looking", id: look, words });
    await wait(seconds);
    tell({ type: "looked", id: look, outcome, words: found });
    await wait(0.9);
  };
  /** Nobody speaks. A press keeps the call, once. */
  const quiet = async (first: number) => {
    await wait(first);
    tell({ type: "quiet", ends_in_seconds: 12 });
    let kept = false;
    stayed = () => { kept = true; for (const go of [...waits]) go(); };
    await wait(12);
    stayed = null;
    if (!kept) return false;
    tell({ type: "quiet", ends_in_seconds: null });
    return true;
  };

  const play = async () => {
    await wait(0.9);
    tell({ type: "opened" });
    await wait(2.6);
    await say("nora", `Hello ${you.name}. I can hear you.`);
    await wait(1);
    await say("person", "Who is coming to dinner on Wednesday?");
    await look(["dinner", "Wednesday", "who's coming", "Harbour Lane", "eight seats", "last time", "group chat", "8 pm", "maybe"], "found", [theo.name, mei.name, ravi.name], 2.6);
    await say("nora", `${theo.name}, ${mei.name} and ${ravi.name} so far. ${theo.name} may be late, and he asked whether we could begin without him and`, 0.7);
    await say("person", `Wait. Can you tell ${ravi.name} that I'll bring the wine?`);
    await wait(1.2);
    await say("nora", "No, I can't write to anybody else from a call. Ask me in our conversation, and I'll show you the words before they go.");
    await wait(0.8);
    await say("person", "Then make me a list of who brings what.");
    await wait(0.6);
    const list = id();
    tell({ type: "asked", id: list, state: "waiting" });
    await say("nora", "I'll see to it. It will be in our conversation.");
    await say("person", "And will it rain?");
    await look([], "unavailable", [], 2.4);
    await say("nora", "I can't get at the weather now. I'm not sure.");
    await wait(1.5);
    sampleSpoken("nora", `${mei.name} brings a salad, ${ravi.name} the bread, ${theo.name} something sweet, and you the wine.`, null);
    tell({ type: "asked", id: list, state: "answered" });
    await say("nora", "The list is there. Is that everyone?");
    await say("person", "Yes, thank you.");
    if (await quiet(9)) {
      await say("nora", "Yes, I'm still here.");
      await quiet(20);
    }
    tell({ type: "ended", reason: "quiet" });
  };
  play().catch((e) => { if (!(e instanceof Over)) throw e; });

  /** Whom its person said the one is whom she does not know. */
  let called: string | null = null, again = () => {};
  /** Who she sees changes while the camera is on. */
  const see = () => {
    const shows: [after: number, status: "ok" | "unavailable", names: string[], others: number][] = [[1, "ok", [], 1], [9, "ok", [you.name, mei.name], 1], [17, "unavailable", [], 0], [22, "ok", [you.name], 0]];
    const whom = (status: "ok" | "unavailable", names: string[], others: number) => tell({ type: "in_view", status, names: others && called ? [...names, called] : names, others: called ? 0 : others, may_be_you: others === 1 && !called && !names.includes(you.name) });
    let since = 0;
    again = () => { const [, ...there] = shows[since]!; whom(...there); };
    seen = shows.map(([after, ...there], i) => setTimeout(() => { since = i; whom(...there); }, after * 1_000));
    // The same people, once a second as she looks: they sway a little and one of them looks aside now and then.
    const now = (second: number) => shows.findLast(([after]) => after <= second) ?? shows[0]!;
    for (let s = 1; s <= 120; s++) seen.push(setTimeout(() => {
      const [, status, names, others] = now(s);
      if (status !== "ok") return;
      const there = [...names, ...Array<null>(others).fill(null)], wide = Math.min(0.26, 0.7 / there.length);
      tell({ type: "faces", took_seconds: 0.038 + 0.014 * Math.sin(s * 1.7), faces: there.map((known, i) => {
        const name = known ?? called;
        const aside = i === 0 && s % 9 > 6, sway = Math.sin(s * 0.8 + i * 2);
        return {
          number: known === null ? 9 : [you.name, mei.name].indexOf(known) + 1, name, by_caller: known === null && name !== null, box: [(i + 0.5) / there.length - wide / 2 + sway * 0.03, 0.26 + 0.02 * Math.cos(s + i), wide, wide * 1.6],
          joined: s === 1 ? "new" : aside ? "place" : "likeness", pictures: s, steady: s === 1 ? null : aside ? 0.31 : 0.9 + 0.06 * sway, likeness: name === null ? null : aside ? 0.28 : 0.66 + 0.08 * sway,
          score: 0.93 + 0.02 * sway, turn: aside ? 0.46 : 0.08 * sway, sharpness: 180 + 60 * sway, size: Math.round(wide * 700),
        };
      }) });
    }, s * 1_000));
  };
  const unsee = () => { seen.forEach(clearTimeout); seen = []; };
  const close = () => { on = false; unsee(); for (const go of [...waits]) go(); };
  return {
    send(what: ArrayBuffer | FromPage) {
      if (what instanceof ArrayBuffer) return;
      if (what.type === "picture" && !seen.length) see();
      if (what.type === "camera_off") unsee();
      if (what.type === "thats_me") setTimeout(() => tell({ type: "in_view", status: "ok", names: [you.name], others: 0, may_be_you: false }), 1_500);
      if (what.type === "name_face") {
        if (Object.values(people).some((p) => p.name === what.name)) tell({ type: "name_refused", reason: "member" });
        else { called = what.name; again(); }
      }
      if (what.type === "stay") stayed?.();
      if (what.type === "hang_up") close();
    },
    waiting: () => 0,
    close,
  };
}
