import { expect, test } from "vitest";
import shared from "../../../tests/fixtures/group_music.json";
import { pick, silent, step, view, wantsMore, type Do, type HeldMusic } from "./queue";

const mei = { id: "mei", name: "Mei" }, theo = { id: "theo", name: "Theo" };
const found = (track: string) => ({ track, title: track, by: null, seconds: 200 });
const add = (id: string): Do => ({ do: "add", id, found: found(id) });
const T = 1_000_000;
const after = (...steps: [Do, number?, typeof mei?][]) => steps.reduce<HeldMusic>((s, [d, at = 0, who = mei]) => step(s, d, who, T + at * 1000), silent(T));
const order = (s: HeldMusic) => [s.now?.song.id ?? null, ...s.next.map((x) => x.id)];

test("the first song plays and the others wait their turn, each under who added it", () => {
  const s = after([add("a")], [add("b"), 1, theo], [add("c"), 2]);
  expect(order(s)).toEqual(["a", "b", "c"]);
  expect(s.next[0]!.added_by).toEqual(theo);
});

test("the same press sent twice adds one song", () => {
  expect(order(after([add("a")], [add("b")], [add("b")]))).toEqual(["a", "b"]);
});

test("two people who skip the same song at once skip one song", () => {
  const s = after([add("a")], [add("b")], [add("c")], [{ do: "past", song: "a" }], [{ do: "past", song: "a" }]);
  expect(order(s)).toEqual(["b", "c"]);
  expect(s.before.map((x) => x.id)).toEqual(["a"]);
});

test("what a person adds goes before what Nora picked, and a pick nobody needs any more is dropped", () => {
  const picked = pick(after([add("a")]), found("p"), "p", T);
  expect(order(step(picked, add("b"), mei, T))).toEqual(["a", "b", "p"]);
  const already = after([add("a")], [add("b")]);
  expect(wantsMore(already)).toBe(false);
  expect(pick(already, found("p"), "p", T)).toBe(already);
});

test("a pick somebody moved up does not let a new song go before those added earlier", () => {
  const picked = pick(after([add("a")]), found("p"), "p", T);
  const s = [add("b"), add("c"), { do: "sooner", song: "p" } as Do, add("d")].reduce((x, d) => step(x, d, mei, T), picked);
  expect(order(s)).toEqual(["a", "p", "b", "c", "d"]);
});

test("a song played next goes first among those waiting, and one taken away is gone", () => {
  const s = after([add("a")], [add("b")], [add("c")], [{ do: "sooner", song: "c" }]);
  expect(order(s)).toEqual(["a", "c", "b"]);
  expect(order(step(s, { do: "remove", song: "c" }, theo, T))).toEqual(["a", "b"]);
});

test("a song moves only while a device plays it, and goes on from there on another device", () => {
  const s = after([add("a")], [{ do: "play_here", device: "one" }, 60], [{ do: "heard", device: "one", song: "a", at: 30 }, 90]);
  expect(view(after([add("a")]), T + 60_000).now!.at).toBe(0);
  expect(view(s, T + 95_000).now!.at).toBe(35);
  const moved = step(s, { do: "play_here", device: "two" }, theo, T + 95_000);
  expect(moved.player).toMatchObject({ device: "two", person: theo });
  expect(view(moved, T + 95_000).now!.at).toBe(35);
  // The first device may still speak once; it no longer decides anything.
  expect(step(moved, { do: "heard", device: "one", song: "a", at: 99 }, mei, T + 96_000)).toBe(moved);
});

test("a pause told late by a device that no longer plays does not stop the one that does", () => {
  const s = after([add("a")], [{ do: "play_here", device: "one" }], [{ do: "play_here", device: "two" }]);
  expect(step(s, { do: "pause", device: "one" }, mei, T)).toBe(s);
  expect(step(s, { do: "pause", device: "two" }, mei, T).now!.paused).toBe(true);
  expect(step(s, { do: "pause" }, mei, T).now!.paused).toBe(true);
});

test("a device that left before any song was added does not stay the one that plays", () => {
  const s = after([{ do: "play_here", device: "one" }]);
  expect([view(s, T + 5_000).player!.quiet, view(s, T + 20_000).player!.quiet]).toEqual([false, true]);
});

test("a device that falls silent is said to be quiet, and the song goes no further than it was heard", () => {
  const s = after([add("a")], [{ do: "play_here", device: "one" }]);
  expect(view(s, T + 10_000).player!.quiet).toBe(false);
  const later = view(s, T + 100_000);
  expect([later.player!.quiet, later.now!.at]).toEqual([true, 12]);
  // Paused, it has nothing to say.
  expect(view(step(s, { do: "pause" }, theo, T + 5_000), T + 100_000)).toMatchObject({ player: { quiet: false }, now: { at: 5, paused: true } });
});

/** The same cases Nora's own rules are run by. */
test.each(shared.cases.map((c) => [c.name, c] as const))("shared: %s", (_, c) => {
  let s = silent(T);
  for (const [at, what, subject, more] of c.steps as [number, string, string, { song: string; at: number }?][]) {
    const now = T + at * 1000;
    if (what === "pick") { s = pick(s, found(subject), subject, now); continue; }
    const d = what === "add" ? add(subject) : what === "heard" ? { do: "heard", device: subject, ...more! } : what.endsWith("_here") ? { do: what, device: subject } : what === "pause" || what === "resume" ? { do: what, ...(subject ? { device: subject } : {}) } : { do: what, song: subject };
    s = step(s, d as Do, mei, now);
  }
  const seen = view(s, T + c.at * 1000);
  const all = { order: order(s), before: s.before.map((x) => x.id), position: seen.now?.at ?? 0, paused: !!seen.now?.paused, player: seen.player?.device ?? null, quiet: !!seen.player?.quiet };
  expect(Object.fromEntries(Object.keys(c.expect).map((k) => [k, all[k as keyof typeof all]]))).toEqual(c.expect);
});
