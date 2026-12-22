import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Do, HeldMusic } from "./queue";
import { silent, step, view } from "./queue";

const you = { id: "you", name: "Ines" };
const said: Do[] = [];
let held: HeldMusic;
/** While set, Nora's answers wait, as they do on a poor connection. */
let slow: Promise<void> | null = null;

vi.mock("../api/proposed", () => ({
  soundOf: (track: string) => `/${track}`,
  proposed: { musicTell: async (d: Do) => { said.push(d); held = step(held, d, you, Date.now()); const payload = view(held, Date.now()); await slow; return { outcome: "ok", when: "", payload }; } },
}));

/** An audio element as far as the speaker knows one. */
class Sound extends EventTarget {
  static last: Sound;
  src = ""; paused = true; ended = false; currentTime = 0; preload = "";
  constructor() { super(); Sound.last = this; }
  async play() { this.paused = false; this.ended = false; }
  pause() { this.paused = true; }
  end() { this.paused = this.ended = true; this.dispatchEvent(new Event("ended")); }
}
const settle = () => vi.advanceTimersByTimeAsync(1);
const add = (id: string) => { held = step(held, { do: "add", id, found: { track: id, title: id, by: null, seconds: 200 } }, you, Date.now()); };

beforeEach(() => { vi.useFakeTimers(); vi.resetModules(); vi.stubGlobal("Audio", Sound); vi.stubGlobal("fetch", async () => { throw new TypeError("no network"); }); said.length = 0; slow = null; held = silent(Date.now()); add("a"); add("b"); add("c"); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

async function started() {
  const speaker = await import("./speaker");
  const done = speaker.playHere(view(held, Date.now()));
  // The touch itself has to start the sound, before Nora has answered.
  expect(Sound.last).toMatchObject({ src: "/a", paused: false });
  expect(await done).toBe(true);
  return speaker;
}

test("the next song starts in the moment one ends, without waiting for an answer, and an old answer does not bring the last one back", async () => {
  const speaker = await started();
  const old = view(held, Date.now());
  let answer = () => {};
  slow = new Promise((r) => { answer = r; });
  Sound.last.end();
  expect(Sound.last).toMatchObject({ src: "/b", paused: false });
  speaker.follow({ ...old, turn: old.turn + 1 });
  expect(Sound.last.src).toBe("/b");
  answer();
  await settle();
  expect(said.at(-1)).toEqual({ do: "past", song: "a" });
  expect([Sound.last.src, held.now!.song.id]).toEqual(["/b", "b"]);
});

test("the next song is held whole before its turn, and is played from there", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => (asked.push(url), new Response(url)));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => `blob:${asked.at(-1)}`, revokeObjectURL: () => {} }));
  await started();
  await settle();
  expect(asked).toEqual(["/b"]);
  Sound.last.end();
  expect(Sound.last).toMatchObject({ src: "blob:/b", paused: false });
  await settle();
  expect(asked).toEqual(["/b", "/c"]);
});

test("a skip and a pause made on another phone are heard from the sound's own clock", async () => {
  await started();
  held = step(held, { do: "past", song: "a" }, you, Date.now());
  vi.setSystemTime(Date.now() + 2_500);
  Sound.last.dispatchEvent(new Event("timeupdate"));
  await settle();
  expect(Sound.last).toMatchObject({ src: "/b", paused: false });
  held = step(held, { do: "pause" }, you, Date.now());
  vi.setSystemTime(Date.now() + 2_500);
  Sound.last.dispatchEvent(new Event("timeupdate"));
  await settle();
  expect(Sound.last).toMatchObject({ src: "/b", paused: true });
});

test("it falls silent when the music is moved to another device", async () => {
  const speaker = await started();
  held = step(held, { do: "play_here", device: "other" }, you, Date.now() + 10);
  speaker.follow(view(held, Date.now()));
  expect([speaker.here.get(), Sound.last.paused]).toEqual([false, true]);
});
