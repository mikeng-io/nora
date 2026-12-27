import { afterEach, beforeEach, expect, test, vi } from "vitest";
import type { Do as Asked, Music } from "./data";
import type { Do, HeldMusic, Song } from "./queue";
import { silent, step, view } from "./queue";

const you = { id: "you", name: "Ines" };
const said: Do[] = [];
let held: HeldMusic;
/** While set, Nora's answers wait, as they do on a poor connection. */
let slow: Promise<void> | null = null;
/** While set, nothing reaches Nora. */
let down = false;
/** What a lock screen or a headset can press. */
const keys: Record<string, () => void> = {};
const freed: string[] = [];
/** Between which seconds a song is heard, where Nora has said so. */
let ends: Record<string, { from: number; to: number }> = {};

/** The rest of what each request said, in order, whether it arrived or not. */
const sent: { id: string; kind: string; subject?: string; number?: number }[] = [];
/** While set, the group's music is no longer theirs. */
let shut = false;
/** While set, she refuses whatever is asked, and says how things stand. */
let no = false;
/** What the lock screen was last told of the song. */
let shown: { artwork: { src: string }[] };
let begun = "";

/** The list as Nora answers it. */
const list = (): Music => {
  const { turn, now, next, player } = view(held, Date.now());
  const entry = ({ track, by: artist, ...rest }: Song) => ({ ...rest, artist, song: track, picture: "none" });
  return { unit: "unit", revision: turn, now: now && { song: entry(now.song), played_seconds: now.at, paused: now.paused }, next: next.map(entry), player };
};
/** The same request by the rules' own names. */
const rule = (d: Asked): Do => {
  const device = held.player?.device ?? "";
  switch (d.kind) {
    case "add": throw new Error("not from here");
    case "go_past": return { do: "past", song: d.subject };
    case "pause": case "resume": return { do: d.kind, device: d.playing === begun ? device : "gone" };
    case "put_next": return { do: "sooner", song: d.subject };
    case "remove": return { do: "remove", song: d.subject };
    case "play_on": begun = d.id; return { do: "play_here", device: d.subject };
    case "stop_on": return { do: "stop_here", device: d.subject };
    case "report": return { do: "heard", device: d.subject === begun ? device : "gone", song: d.entry ?? "", at: d.played_seconds };
  }
};

vi.mock("./data", () => ({
  soundOf: (song: string) => `/${song}`,
  pictureOf: (key: string) => `/pictures/${key}`,
  loudnessOf: async (song: string) => ({ payload: ends[song] ? { levels: new Uint8Array(), ...ends[song] } : null }),
  change: async (_unit: string, d: Asked) => {
    sent.push(d);
    if (down) return { outcome: "unavailable", list: null };
    if (shut) return { outcome: "rejected", list: null };
    if (no) return { outcome: "rejected", list: list() };
    const does = rule(d);
    said.push(does);
    held = step(held, does, you, Date.now());
    const now = list();
    await slow;
    return { outcome: "complete", list: now };
  },
}));

/** An audio element as far as the speaker knows one. */
class Sound extends EventTarget {
  static all: Sound[] = [];
  src = ""; paused = true; ended = false; currentTime = 0; preload = ""; readyState = 4; error: unknown = null;
  constructor() { super(); Sound.all.push(this); }
  load() { this.paused = true; }
  removeAttribute() { this.src = ""; }
  async play() { this.paused = false; this.ended = false; }
  pause() { this.paused = true; }
  end() { this.paused = this.ended = true; this.dispatchEvent(new Event("ended")); }
}
const settle = () => vi.advanceTimersByTimeAsync(1);
/** How the page was come to, as the browser tells it. */
const came = (type: string) => Object.defineProperty(performance, "getEntriesByType", { configurable: true, value: () => [{ type }] });
const add = (id: string) => { held = step(held, { do: "add", id, found: { track: id, title: id, by: null, seconds: 200 } }, you, Date.now()); };

beforeEach(() => {
  Object.defineProperty(navigator, "mediaSession", { configurable: true, value: { metadata: null, setActionHandler: (k: string, f: () => void) => { keys[k] = f; } } });
  vi.stubGlobal("MediaMetadata", class { constructor(of: typeof shown) { shown = of; } });
  sessionStorage.clear();
  came("navigate");
  vi.useFakeTimers(); vi.resetModules(); vi.stubGlobal("Audio", Sound); vi.stubGlobal("fetch", async () => { throw new TypeError("no network"); }); said.length = sent.length = Sound.all.length = 0; slow = null; down = shut = no = false; freed.length = 0; ends = {}; held = silent(Date.now()); add("a"); add("b"); add("c"); });
afterEach(() => { vi.useRealTimers(); vi.unstubAllGlobals(); });

async function started() {
  const speaker = await import("./speaker");
  const done = speaker.playHere("unit", list());
  // The touch itself has to start the sound, before Nora has answered.
  expect(Sound.all[0]!).toMatchObject({ src: "/a", paused: false });
  expect(await done).toBe(true);
  return speaker;
}

test("the next song starts in the moment one ends, without waiting for an answer, and an old answer does not bring the last one back", async () => {
  const speaker = await started();
  const old = list();
  let answer = () => {};
  slow = new Promise((r) => { answer = r; });
  Sound.all[0]!.end();
  expect(Sound.all[0]!).toMatchObject({ src: "/b", paused: false });
  speaker.follow({ ...old, revision: old.revision + 1 });
  expect(Sound.all[0]!.src).toBe("/b");
  answer();
  await settle();
  expect(said.at(-1)).toEqual({ do: "past", song: "a" });
  expect([Sound.all[0]!.src, held.now!.song.id]).toEqual(["/b", "b"]);
});

test("the next song is held whole before its turn, and is played from there", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => (asked.push(url), new Response(url)));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => `blob:${asked.at(-1)}`, revokeObjectURL: () => {} }));
  await started();
  await settle();
  expect(asked).toEqual(["/b"]);
  const [one, other] = Sound.all as [Sound, Sound];
  expect(other).toMatchObject({ src: "blob:/b" });
  one.end();
  expect([one.paused, other.src, other.paused]).toEqual([true, "blob:/b", false]);
  await settle();
  expect(asked).toEqual(["/b", "/c"]);
  // Back again for the one after, and the element that has fallen silent says nothing.
  expect(one.src).toBe("blob:/c");
  const before = said.length;
  one.dispatchEvent(new Event("pause"));
  expect(said.length).toBe(before);
  other.end();
  expect([one.src, one.paused]).toEqual(["blob:/c", false]);
});

test("where a phone refuses the second element, the first one plays the song it held", async () => {
  vi.stubGlobal("fetch", async (url: string) => new Response(url));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => "blob:b", revokeObjectURL: () => {} }));
  const speaker = await started();
  await settle();
  const [one, other] = Sound.all as [Sound, Sound];
  other.play = async () => { throw new DOMException("", "NotAllowedError"); };
  one.end();
  await settle();
  expect([speaker.here.get(), one.src, one.paused]).toEqual(["unit", "blob:b", false]);
});

test("a skip and a pause made on another phone are heard from the sound's own clock", async () => {
  await started();
  held = step(held, { do: "past", song: "a" }, you, Date.now());
  vi.setSystemTime(Date.now() + 2_500);
  Sound.all[0]!.dispatchEvent(new Event("timeupdate"));
  await settle();
  expect(Sound.all[0]!).toMatchObject({ src: "/b", paused: false });
  held = step(held, { do: "pause" }, you, Date.now());
  vi.setSystemTime(Date.now() + 2_500);
  Sound.all[0]!.dispatchEvent(new Event("timeupdate"));
  await settle();
  expect(Sound.all[0]!).toMatchObject({ src: "/b", paused: true });
});

test("it falls silent when the music is moved to another device", async () => {
  const speaker = await started();
  held = step(held, { do: "play_here", device: "other" }, you, Date.now() + 10);
  speaker.follow(list());
  expect([speaker.here.get(), Sound.all[0]!.paused]).toEqual([null, true]);
  // Nor does a key on the lock screen bring it back.
  keys.play!();
  expect(Sound.all.map((a) => [a.src, a.paused])).toEqual([["", true], ["", true]]);
});

/** The clock of the sound, two reports later. */
const later = async () => { for (const _ of [1, 2]) { vi.setSystemTime(Date.now() + 2_500); Sound.all.forEach((a) => a.dispatchEvent(new Event("timeupdate"))); await settle(); } };
/** Songs can be fetched, and are held under their own name. */
const fetching = (status = 200) => {
  vi.stubGlobal("fetch", async (url: string) => Object.assign(new Response(url, { status }), { blob: async () => url }));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (url: unknown) => `blob:${url as string}`, revokeObjectURL: (url: string) => freed.push(url) }));
};

test("a song's end that did not reach Nora is told again until it does, and the song does not come back", async () => {
  await started();
  await settle();
  down = true;
  Sound.all[0]!.end();
  await later();
  expect([Sound.all[0]!.src, held.now!.song.id]).toEqual(["/b", "a"]);
  down = false;
  await later();
  expect([Sound.all[0]!.src, held.now!.song.id, held.before.length]).toEqual(["/b", "b", 1]);
  // And what the others do is heard again.
  held = step(held, { do: "past", song: "b" }, you, Date.now());
  await later();
  expect(Sound.all[0]!.src).toBe("/c");
});

test("a pause on this device is told once, also when it is told late, and one made by the others is not told back", async () => {
  await started();
  await settle();
  const one = Sound.all[0]!;
  down = true;
  one.pause();
  one.dispatchEvent(new Event("pause"));
  await later();
  down = false;
  await later();
  expect([one.paused, held.now!.paused]).toEqual([true, true]);
  held = step(held, { do: "resume" }, you, Date.now());
  await later();
  one.dispatchEvent(new Event("play"));
  held = step(held, { do: "pause" }, you, Date.now());
  await later();
  one.dispatchEvent(new Event("pause"));
  await settle();
  expect(said.filter((d) => d.do === "pause" || d.do === "resume")).toEqual([{ do: "pause", device: expect.any(String) }]);
  // A song that arrives paused starts and stops at once here, which nobody did.
  one.dispatchEvent(new Event("play"));
  await settle();
  expect(said.some((d) => d.do === "resume")).toBe(false);
});

test("pressing Play here again on the device that plays keeps the next song it holds", async () => {
  fetching();
  const speaker = await started();
  await settle();
  await speaker.playHere("unit", list());
  Sound.all[0]!.end();
  expect(Sound.all[1]).toMatchObject({ src: "blob:/b", paused: false });
});

test("the silence at the end of a song and at the start of the next is not played", async () => {
  fetching();
  ends = { a: { from: 0, to: 34 }, b: { from: 1.5, to: 200 } };
  await started();
  await settle();
  const [one, other] = Sound.all as [Sound, Sound];
  other.dispatchEvent(new Event("loadedmetadata"));
  expect(other.currentTime).toBe(1.5);
  one.currentTime = 33.9;
  one.dispatchEvent(new Event("timeupdate"));
  expect(other.paused).toBe(true);
  one.currentTime = 34.1;
  one.dispatchEvent(new Event("timeupdate"));
  expect([one.paused, other.paused, other.currentTime]).toEqual([true, false, 1.5]);
  await settle();
  expect(held.now!.song.id).toBe("b");
});

test("a download of the next song that is cut off is tried again after a while", async () => {
  let tries = 0;
  vi.stubGlobal("fetch", async (url: string) => Object.assign(new Response(url), { blob: async () => { if (++tries === 1) throw new TypeError("cut off"); return url; } }));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: (url: unknown) => `blob:${url as string}`, revokeObjectURL: () => {} }));
  await started();
  await settle();
  vi.setSystemTime(Date.now() + 5_000);
  await later();
  expect([tries, Sound.all[1]!.src]).toEqual([2, "blob:/b"]);
});

test("an answer older than the last one is not followed", async () => {
  const speaker = await started();
  const old = list();
  held = step(held, { do: "past", song: "a" }, you, Date.now() + 10);
  speaker.follow(list());
  speaker.follow(old);
  expect(Sound.all[0]!.src).toBe("/b");
});

test("the element that is not the one that sounds says nothing, and a song that was held is let go", async () => {
  fetching();
  const speaker = await started();
  await settle();
  held = step(held, { do: "past", song: "a" }, you, Date.now() + 10);
  speaker.follow(list());
  await settle();
  const [one, other] = Sound.all as [Sound, Sound];
  expect([one.src, other.src, other.paused]).toEqual(["blob:/c", "blob:/b", false]);
  const before = said.length;
  for (const what of ["pause", "ended", "error", "timeupdate"]) one.dispatchEvent(new Event(what));
  await settle();
  expect([said.length, other.src]).toEqual([before, "blob:/b"]);
  speaker.follow({ ...list(), revision: held.turn + 1, player: null });
  expect(freed).toEqual(["blob:/c", "blob:/b"]);
});

test("a phone that starts the held song before its turn is stopped at once, and that is reported while nobody is told of a pause", async () => {
  fetching();
  const reported: Error[] = [];
  vi.stubGlobal("reportError", (e: Error) => reported.push(e));
  await started();
  const [one, other] = Sound.all as [Sound, Sound];
  await settle();
  const before = said.length, starts = async (a: Sound) => { await a.play(); a.dispatchEvent(new Event("play")); };
  expect([other.src, other.paused]).toEqual(["blob:/b", true]);
  await starts(other);
  await settle();
  expect([one.src, one.paused, other.src, other.paused, reported.length, said.length]).toEqual(["/a", false, "blob:/b", true, 1, before]);
  // Its turn comes, and then it is the last song that may not start again.
  one.end();
  await starts(other);
  expect([one.paused, other.paused, reported.length]).toEqual([true, false, 1]);
  await starts(one);
  expect([one.paused, other.paused, reported.length]).toEqual([true, false, 2]);
  // Word of a start that comes after it was stopped is nothing new.
  one.dispatchEvent(new Event("play"));
  expect(reported.length).toBe(2);
});

test("the silent clip that opens the second element is let run", async () => {
  vi.stubGlobal("reportError", () => { throw new Error("reported"); });
  await started();
  const other = Sound.all[1]!;
  other.dispatchEvent(new Event("play"));
  expect([other.src.startsWith("data:"), other.paused]).toEqual([true, false]);
});

test("the music ends when the person signs out, also before Nora has answered them", async () => {
  const speaker = await started();
  const { session } = await import("../shell/session");
  session.set({ ...session.get(), person: "somebody" });
  expect([speaker.here.get(), Sound.all[0]!.src]).toEqual([null, ""]);
  let answer = () => {};
  slow = new Promise((r) => { answer = r; });
  const done = speaker.playHere("unit", list());
  session.set({ ...session.get(), person: null });
  answer();
  expect([await done, speaker.here.get(), Sound.all[0]!.src]).toEqual([false, null, ""]);
});

test("only a song Nora does not have is passed over; when she cannot answer it is tried again from where it was", async () => {
  await started();
  await settle();
  const one = Sound.all[0]!;
  for (const answer of [async () => { throw new TypeError(); }, async () => new Response("", { status: 503 })]) {
    vi.stubGlobal("fetch", answer);
    one.currentTime = 40;
    one.src = "broken";
    one.dispatchEvent(new Event("error"));
    await vi.advanceTimersByTimeAsync(3_100);
    one.dispatchEvent(new Event("loadedmetadata"));
    expect([one.src, one.currentTime]).toEqual(["/a", 40]);
  }
  vi.stubGlobal("fetch", async () => new Response("", { status: 404 }));
  one.dispatchEvent(new Event("error"));
  await settle();
  expect([one.src, held.now!.song.id]).toEqual(["/b", "b"]);
});

test("a next song that cannot be fetched is asked for again after a while, not at every report", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => (asked.push(url), new Response("", { status: 503 })));
  await started();
  await later();
  expect(asked).toEqual(["/b"]);
  vi.setSystemTime(Date.now() + 5_000);
  await later();
  expect(asked).toEqual(["/b", "/b"]);
});

test("what is told again is the same request, and every report names this playing under a number that rises", async () => {
  await started();
  await settle();
  down = true;
  Sound.all[0]!.end();
  await later();
  down = false;
  await later();
  const ends = sent.filter((d) => d.kind === "go_past");
  expect([ends.length > 1, new Set(ends.map((d) => d.id)).size]).toEqual([true, 1]);
  await later();
  await later();
  const reports = sent.filter((d) => d.kind === "report");
  expect(reports.map((d) => [d.subject, d.number])).toEqual(reports.map((_, i) => [begun, i + 1]));
  expect(reports.length).toBeGreaterThan(2);
});

test("it falls silent when the group's music is no longer theirs, whether it reports or tells a song's end", async () => {
  for (const by of [later, async () => { Sound.all[0]!.end(); await settle(); }]) {
    vi.resetModules();
    Sound.all.length = 0;
    held = silent(Date.now()); add("a"); add("b");
    shut = false;
    const speaker = await started();
    await settle();
    shut = true;
    await by();
    expect([speaker.here.get(), Sound.all.map((a) => [a.src, a.paused])]).toEqual([null, [["", true], ["", true]]]);
  }
});

test("a sound refused before Nora said this device plays is tried again", async () => {
  let answer = () => {};
  slow = new Promise((r) => { answer = r; });
  const speaker = await import("./speaker");
  const done = speaker.playHere("unit", list());
  const one = Sound.all[0]!;
  one.error = { code: 4 };
  one.dispatchEvent(new Event("error"));
  answer();
  await done;
  vi.stubGlobal("fetch", async () => new Response("", { status: 503 }));
  one.src = "broken";
  await vi.advanceTimersByTimeAsync(3_100);
  expect(one.src).toBe("/a");
});

test("another group's list is not followed, and playing for another group stops the first", async () => {
  const speaker = await started();
  const theirs = { ...list(), unit: "other", revision: held.turn + 9, now: null };
  speaker.follow(theirs);
  expect(Sound.all[0]!.paused).toBe(false);
  await speaker.playHere("other", null);
  expect(sent.map((d) => d.kind).filter((k) => k !== "report")).toEqual(["play_on", "stop_on", "play_on"]);
  expect(speaker.here.get()).toBe("other");
});

/** Downloads that never end by themselves, and the one element that sounds, reporting as its clock runs. */
function slowLine() {
  const asked: { url: string; signal: AbortSignal }[] = [];
  vi.stubGlobal("fetch", (url: string, { signal }: { signal: AbortSignal }) => { asked.push({ url, signal }); return new Promise((_, no) => signal.addEventListener("abort", () => no(new DOMException("", "AbortError")))); });
  const report = async () => { vi.setSystemTime(Date.now() + 2_500); Sound.all[0]!.dispatchEvent(new Event("timeupdate")); await settle(); };
  return { report, urls: () => asked.map((a) => a.url), stopped: () => asked.map((a) => a.signal.aborted) };
}
async function startedSlowly(at = 0) {
  if (at) { held = step(held, { do: "play_here", device: "other" }, you, Date.now()); held = step(held, { do: "heard", device: "other", song: "a", at }, you, Date.now()); }
  const speaker = await import("./speaker"), done = speaker.playHere("unit", list());
  Sound.all[0]!.readyState = 3;
  Sound.all[0]!.currentTime = at;
  await done;
  return speaker;
}

test("on a slow line the next song waits until the one that sounds has enough, or for ten seconds of it", async () => {
  const line = slowLine();
  await startedSlowly(60);
  await line.report();
  Sound.all[0]!.currentTime = 69;
  await line.report();
  expect(line.urls()).toEqual([]);
  Sound.all[0]!.currentTime = 71;
  await line.report();
  expect(line.urls()).toEqual(["/b"]);
});

test("a song whose turn comes before it is whole is not fetched twice at once, also before Nora has answered", async () => {
  const line = slowLine();
  await startedSlowly();
  Sound.all[0]!.readyState = 4;
  await line.report();
  expect(line.stopped()).toEqual([false]);
  let answer = () => {};
  slow = new Promise((r) => { answer = r; });
  Sound.all[0]!.end();
  expect([Sound.all[0]!.src, line.stopped()]).toEqual(["/b", [true]]);
  answer();
});

test("on a slow line the silence at the start of a song whose turn comes early is still not played", async () => {
  ends = { b: { from: 1.5, to: 190 } };
  const line = slowLine();
  await startedSlowly();
  await line.report();
  Sound.all[0]!.end();
  Sound.all[0]!.currentTime = 0;
  Sound.all[0]!.dispatchEvent(new Event("loadedmetadata"));
  expect([line.urls(), Sound.all[0]!.src, Sound.all[0]!.currentTime]).toEqual([[], "/b", 1.5]);
});

test("a song that was whole is fetched again when it is next once more, and after a whole one the next is fetched at once", async () => {
  const asked: string[] = [];
  vi.stubGlobal("fetch", async (url: string) => (asked.push(url), new Response(url)));
  vi.stubGlobal("URL", Object.assign(URL, { createObjectURL: () => `blob:${asked.at(-1)}`, revokeObjectURL: () => {} }));
  await started();
  await settle();
  const one = Sound.all[0]!, report = async () => { vi.setSystemTime(Date.now() + 2_500); one.dispatchEvent(new Event("timeupdate")); await settle(); };
  one.readyState = 3;
  held = step(held, { do: "sooner", song: "c" }, you, Date.now());
  await report();
  held = step(held, { do: "sooner", song: "b" }, you, Date.now());
  await report();
  expect(asked).toEqual(["/b"]);
  one.readyState = 4;
  await report();
  expect(asked).toEqual(["/b", "/b"]);
  Sound.all[1]!.readyState = 1;
  one.end();
  await settle();
  expect(asked).toEqual(["/b", "/b", "/c"]);
});

test("the silent clip that opens an element lasts a second: Chrome pauses a song that starts as an empty one ends", async () => {
  await started();
  const clip = atob(Sound.all[1]!.src.split(",")[1]!);
  expect([clip.slice(0, 4), clip.length - 44, [...new Set(clip.slice(44))]]).toEqual(["RIFF", 8000, ["\x80"]]);
});

test("a press on this device changes the sound before Nora answers, and is told once", async () => {
  const speaker = await started();
  await settle();
  const one = Sound.all[0]!;
  slow = new Promise(() => {});
  speaker.press(true);
  expect([one.paused, speaker.local.get()!.paused]).toEqual([true, true]);
  // The element's own word of it adds nothing.
  one.dispatchEvent(new Event("pause"));
  await settle();
  expect(said.filter((d) => d.do === "pause")).toHaveLength(1);
  speaker.press(false);
  expect([one.paused, speaker.local.get()!.paused]).toEqual([false, false]);
  speaker.skip();
  expect([one.src, one.paused, speaker.local.get()!.entry.title]).toEqual(["/b", false, "b"]);
});

test("what Nora refuses goes back, and that is kept to be said", async () => {
  const speaker = await started();
  await settle();
  const one = Sound.all[0]!;
  no = true;
  speaker.press(true);
  expect(one.paused).toBe(true);
  await settle();
  expect([one.paused, speaker.local.get()!.paused, speaker.refused.get()]).toEqual([false, false, { unit: "unit", entry: "a", paused: false }]);
  speaker.skip();
  expect(one.src).toBe("/b");
  await settle();
  expect([one.src, speaker.refused.get()?.entry]).toEqual(["/a", "a"]);
  no = false;
  speaker.press(true);
  expect(speaker.refused.get()).toBe(null);
});

test("a key pressed while the sound has failed is still told, and the next try leaves it paused", async () => {
  const speaker = await started();
  await settle();
  const one = Sound.all[0]!;
  vi.stubGlobal("fetch", async () => new Response("", { status: 503 }));
  one.paused = true;
  one.dispatchEvent(new Event("error"));
  await settle();
  speaker.press(true);
  await settle();
  expect(held.now!.paused).toBe(true);
  await vi.advanceTimersByTimeAsync(3_100);
  expect([one.paused, speaker.local.get()!.paused, held.now!.paused]).toEqual([true, true, true]);
});

test("the lock screen is given the picture of the song", async () => {
  await started();
  expect(shown.artwork).toEqual([{ src: `${location.origin}/pictures/none` }]);
});

test("after a page is loaded again it still knows that it was the one that played, and a copied tab does not", async () => {
  const was = (await started()).device;
  came("reload");
  vi.resetModules();
  const again = await import("./speaker");
  expect([again.before, again.device === was, again.local.get()]).toEqual([was, false, null]);
  came("navigate");
  vi.resetModules();
  expect((await import("./speaker")).before).toBe(null);
});

test("a skip Nora has not answered takes no other, and it is kept that she was asked in vain", async () => {
  const speaker = await started();
  await settle();
  down = true;
  // Owed from the moment it is pressed, before she has said anything.
  expect([speaker.skip(), speaker.passing.get()]).toEqual([true, "told"]);
  await settle();
  vi.setSystemTime(Date.now() + 1_000);
  expect([speaker.skip(), Sound.all[0]!.src, speaker.passing.get()]).toEqual([false, "/b", "unanswered"]);
  down = false;
  await later();
  expect([speaker.passing.get(), held.now!.song.id]).toEqual([null, "b"]);
  // A device that stops playing owes nothing more.
  down = true;
  vi.setSystemTime(Date.now() + 1_000);
  speaker.skip();
  await settle();
  speaker.stopHere();
  expect(speaker.passing.get()).toBe(null);
});

test("next on a headset or a locked screen passes over one song for a double press", async () => {
  await started();
  await settle();
  keys.nexttrack!();
  await vi.advanceTimersByTimeAsync(150);
  keys.nexttrack!();
  await settle();
  expect([Sound.all[0]!.src, held.now!.song.id]).toEqual(["/b", "b"]);
});

test("what was refused does not come back when the list stands so again", async () => {
  const speaker = await started();
  await settle();
  no = true;
  speaker.press(true);
  await settle();
  const stood = list();
  expect(speaker.refused.get()).not.toBe(null);
  speaker.follow({ ...stood, now: { ...stood.now!, paused: true } });
  speaker.follow(stood);
  expect(speaker.refused.get()).toBe(null);
});

test("what was refused is no longer said once something was done, and nothing is said of music that is no longer theirs", async () => {
  const speaker = await started();
  await settle();
  no = true;
  speaker.press(true);
  await settle();
  expect(speaker.refused.get()).not.toBe(null);
  no = false;
  await speaker.tell("unit", { id: "x", kind: "remove", subject: "c" });
  expect(speaker.refused.get()).toBe(null);
  shut = true;
  speaker.press(true);
  await settle();
  expect([speaker.here.get(), speaker.refused.get()]).toEqual([null, null]);
});
