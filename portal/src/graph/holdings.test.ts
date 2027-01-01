import { onlineManager, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, onTestFinished, test, vi } from "vitest";
import type { ThreadItem } from "../api/client";
import type { Holding } from "../api/holdings";
import { group } from "../threads/group";
import { breakOff, FARTHEST, graphQuery, openingQuery, OUT, SLICES, WINDOW, type Held } from "./holdings";
import { lineSize, markSize } from "./loom";
import type { Graph, Knot } from "./model";
import { hours, line, matter, memory, nora, NOW, row } from "./testing";
import { wordsOf } from "./words";

vi.mock("../now", () => ({ nowMs: () => Date.now(), now: () => new Date(), pace: () => 1 }));
vi.mock("../api/holdings", async (original) => ({ ...(await original<object>()), ...(await import("./testing")).answers }));

// Reads wait until it is known who is signed in.
beforeEach(() => { vi.useFakeTimers({ now: NOW }); onlineManager.setOnline(true); });
afterEach(() => { left.splice(0).forEach((leave) => leave()); vi.useRealTimers(); });
const pass = (ms: number) => vi.advanceTimersByTimeAsync(ms);
const left: (() => void)[] = [];

/** Somebody opens the page and looks. */
async function look(client = memory(), me = "ben") {
  const page = new QueryObserver(client, graphQuery(me)), leave = page.subscribe(() => {});
  left.push(leave);
  await pass(1);
  return { client, page, leave, held: page.getCurrentResult().data! };
}
const ids = (knots: Iterable<Knot>) => [...knots].map((k) => k.row.id);
const asked = () => nora.words.flat();
const day = (n: number) => 24 * n;
const said = (id: string, days: number, more: Partial<Holding> = {}) => row(id, "item", "message", day(days), { by: "ann", ...more });

test("the slices follow each other without a gap or a row that comes twice, however few a page holds", async () => {
  // One at every border, and one just before and after it.
  const edges = Array.from({ length: SLICES + 1 }, (_, i) => (WINDOW / SLICES) * i);
  const all = edges.flatMap((at) => [said(`on ${at}`, at), said(`before ${at}`, at + 0.001), said(`after ${at}`, Math.max(0, at - 0.001))]);
  nora.begin(all);
  nora.page = 2;
  const { held } = await look();
  const there = ids(held.graph.get().knots);
  // A stretch begins after its first moment, which is the last one of what came before.
  expect(there.toSorted()).toEqual(all.map((r) => r.id).filter((id) => ![`on ${WINDOW}`, `before ${WINDOW}`].includes(id)).toSorted());
  const slices = nora.shapes.flatMap((a) => ("since" in a && a.cursor === null && a.limit > 1 ? [a] : [])).sort((a, b) => a.since.localeCompare(b.since));
  expect(slices.map((a) => a.until)).toEqual([...slices.slice(1).map((a) => a.since), undefined]);
  expect(slices[0]!.since).toBe(hours(-day(WINDOW)));
});

test("the newest weeks and what is open are there first, and the weeks before them join in their order, whichever comes sooner", async () => {
  nora.begin([...matter(), said("this month", 20), said("last month", 40), said("before", 55)]);
  // The slice from 30 to 45 days ago takes the longest.
  nora.lag = (asked) => ("until" in asked && asked.until && hours(-day(30)) === asked.until ? 5_000 : 100);
  const { client, page } = await look();
  await pass(150);
  const { graph } = page.getCurrentResult().data!, first = graph.get(), places = first.knots.map((k) => ({ k, at: [k.t, k.y, k.z] }));
  expect([first.of("aim") !== undefined, first.of("before"), first.since > -WINDOW, page.getCurrentResult().data!.back.get()]).toEqual([true, undefined, true, true]);
  await pass(2_000);
  // What is older came long ago, and waits for what stands before it.
  expect([ids(graph.get().knots)[0], graph.get().since]).toEqual(["this month", -30]);
  await pass(5_000);
  expect([ids(graph.get().knots).slice(0, 3), graph.get().whole, client.getQueryData<Held>(["graph"])!.back.get()]).toEqual([["before", "last month", "this month"], true, false]);
  for (const { k, at } of places) expect([graph.get().of(k.row.id), [k.t, k.y, k.z]]).toEqual([k, at]);
});

/** A matter as Threads lists it, by the row it hangs on. */
const matterOf = (anchor: string, more: Partial<ThreadItem> = {}) => ({ id: `thread-of-${anchor}`, unit: "unit", anchor, title: `title of ${anchor}`, text: null, summary: null, people: [], next: [], next_delivery_at: null, ...more }) as unknown as ThreadItem;

test("the first answer is drawn while all others are still on their way, and nothing that stands moves as the rest comes", async () => {
  nora.begin([...matter(), ...Array.from({ length: 400 }, (_, i) => said(`said-${i}`, 0.5 + i / 30, { by: i % 2 ? "ann" : "ben" }))]);
  nora.lag = (asked) => ("since" in asked && !asked.until && asked.cursor === null ? 100 : 60_000);
  const { page } = await look();
  await pass(150);
  const { graph } = page.getCurrentResult().data!, first = graph.get(), places = first.knots.map((k) => ({ k, at: [k.t, k.y, k.z] }));
  expect([first.knots.length, first.of("aim") !== undefined, first.lanes.length]).toEqual([125, true, 4]);
  nora.lag = null;
  await pass(400_000);
  expect([graph.get().knots.length, graph.get().since, graph.get().lanes]).toEqual([406, -FARTHEST, first.lanes]);
  for (const { k, at } of places) expect([graph.get().of(k.row.id), [k.t, k.y, k.z]]).toEqual([k, at]);
  // Each stretch is one drawing, however many answers it came in.
  expect(graph.get().layers).toHaveLength(SLICES + 1);
});

test("the group that the other pages show is asked for first", async () => {
  nora.begin([said("here", 1), said("there", 1)]);
  nora.units = { there: "other" };
  group.set("other");
  onTestFinished(() => group.set(null));
  await look(memory("unit", "other"));
  expect(nora.shapes[0]).toMatchObject({ unit: "other" });
});

test("what goes on is what Threads lists, by its name before its words came and however old it is, and then not everything that is open is read", async () => {
  const old = row("old plan", "claim", "situation", day(200), { state: "current" }), quiet = row("noise", "claim", "situation", 3, { state: "current" });
  nora.begin([...matter(), old, quiet]);
  nora.takes = 100;
  const client = memory(), page = new QueryObserver(client, graphQuery("ben"));
  left.push(page.subscribe(() => {}));
  await pass(1);
  const held = client.getQueryData(openingQuery.queryKey)!();
  held.name();
  held.name([matterOf("old plan"), matterOf("aim", { people: [{ id: "cleo", name: "Cleo" }] })]);
  await pass(101);
  const { matters, lanes, of } = held.graph.get();
  expect(ids(matters!)).toContain("aim");
  expect([wordsOf(of("aim")!), lanes.map((l) => l.by)]).toEqual(["title of aim", expect.arrayContaining(["cleo"])]);
  await pass(10_000);
  expect([ids(held.graph.get().matters!), nora.shapes.some((a) => "open" in a)]).toEqual([["old plan", "aim"], false]);
  // Where the list cannot be read any more the picture goes by what it holds itself.
  held.name(null);
  expect(held.graph.get().matters).toBeNull();
});

test("never more than a few questions are out at once, words and all, and the newest weeks are asked for first", async () => {
  const units = Array.from({ length: 5 }, (_, i) => `unit ${i}`);
  nora.begin(Array.from({ length: 200 }, (_, i) => said(`said-${i}`, i / 4)));
  nora.units = Object.fromEntries(nora.rows.map((r, i) => [r.id, units[i % 5]!]));
  nora.takes = 1_000;
  const { page } = await look(memory(...units));
  await pass(3_500);
  const held = page.getCurrentResult().data!;
  held.say(held.graph.get().knots);
  await pass(30_000);
  expect([nora.most, held.graph.get().knots.length, held.graph.get().knots.filter((k) => k.read).length > 0]).toEqual([OUT, 200, true]);
  const from = nora.shapes.filter((a) => a.limit > 1).flatMap((a) => ("since" in a ? [a.since] : []));
  expect(from.slice(0, 30)).toEqual(from.slice(0, 30).toSorted().reverse());
});

test("who leaves has nothing more asked, and whoever comes back has it read on from there", async () => {
  nora.begin([...matter(), said("last month", 40), said("before", 55)]);
  nora.takes = 1_000;
  nora.lag = (asked) => ("until" in asked && asked.until === hours(-day(45)) ? 2_000 : 0);
  const { client, page, leave } = await look();
  await pass(1_100);
  const held = page.getCurrentResult().data!;
  expect([held.graph.get().since, held.graph.get().of("before")]).toEqual([-45, undefined]);
  leave();
  breakOff(client);
  const count = nora.shapes.length;
  await pass(60_000);
  expect([nora.shapes.length, held.back.get(), held.graph.get().of("aim") !== undefined]).toEqual([count, false, true]);
  nora.shapes = [];
  const { held: again } = await look(client);
  expect(again).toBe(held);
  await pass(1_500);
  // The newest slices are there already, so the first questions are for those before them.
  expect(nora.shapes[0]).toMatchObject({ until: hours(-day(45)) });
  await pass(10_000);
  expect([held.graph.get().since <= -WINDOW, held.graph.get().of("before") !== undefined, held.graph.get().whole]).toEqual([true, true, true]);
});

test("who leaves before anything came has nothing more asked, and it begins anew for whoever comes back", async () => {
  nora.begin(matter());
  nora.takes = 1_000;
  const { client, leave } = await look();
  leave();
  breakOff(client);
  const count = nora.shapes.length;
  await pass(10_000);
  expect([nora.shapes.length, count]).toEqual([OUT, OUT]);
  const { page } = await look(client);
  await pass(5_000);
  expect(ids(page.getCurrentResult().data!.graph.get().knots)).toContain("aim");
});

test("nothing is shown of a picture that could not be read whole", async () => {
  nora.begin(matter());
  nora.silent = "shapes";
  const { page } = await look();
  await pass(3_000);
  expect(page.getCurrentResult()).toMatchObject({ data: undefined, isError: true });
});

test("a part of the first read that fails once or twice is asked for again, and the picture is whole", async () => {
  nora.begin(matter());
  let failed = 0;
  nora.broken = (asked) => "open" in asked && failed++ < 2;
  const { page } = await look();
  await pass(3_000);
  const graph = page.getCurrentResult().data!.graph.get();
  expect([failed >= 2, graph.whole, graph.knots.length]).toEqual([true, true, 6]);
});

test("a part of the first read that gets no answer at all is asked three times, not more", async () => {
  nora.begin(matter());
  let tries = 0;
  nora.broken = (asked) => "open" in asked && !!++tries;
  // Silence, which the cache would else ask over by itself.
  nora.silence = true;
  await look();
  await pass(20_000);
  expect(tries).toBe(3);
});

test("a part of the first read that cannot be had leaves the rest drawn and said to lack something, and is asked for later", async () => {
  // The newest slice is the one without an end.
  nora.begin([...matter(), said("older", 40)]);
  nora.broken = (asked) => "since" in asked && !asked.until;
  const { page } = await look();
  await pass(3_000);
  const held = page.getCurrentResult().data!;
  expect(held.graph.get().whole).toBe(false);
  expect(ids(held.graph.get().knots)).toContain("older");
  expect(ids(held.graph.get().knots)).not.toContain("asked");
  nora.broken = null;
  await pass(130_000);
  expect(held.graph.get().whole).toBe(true);
  expect(ids(held.graph.get().knots)).toContain("asked");
});

test("a large page that Nora has no time for is asked for as small ones", async () => {
  nora.begin([...matter(), said("older", 40)]);
  nora.broken = (asked) => (asked as { limit?: number }).limit === 1_000;
  const { page } = await look();
  await pass(3_000);
  const { graph } = page.getCurrentResult().data!;
  expect([ids(graph.get().knots).includes("older"), graph.get().whole]).toEqual([true, true]);
});

test.each([["soon", 0], ["late", 10_000]])("in two units, where one cannot be read and the other answers %s, the other is drawn", async (_, lag) => {
  nora.begin([...matter(), said("elsewhere", 3)]);
  Object.assign(nora, { units: { elsewhere: "other" }, takes: 100, broken: (asked: { unit: string }) => asked.unit === "unit", lag: (asked: { unit: string }) => (asked.unit === "other" ? lag : 0) });
  const { page } = await look(memory("unit", "other"));
  await pass(30_000);
  const graph = page.getCurrentResult().data!.graph.get();
  expect([ids(graph.knots), graph.whole]).toEqual([["elsewhere"], false]);
});

test("where nothing answers in any unit, that is said after one round, however many units there are", async () => {
  nora.begin(matter());
  nora.silent = "shapes";
  const units = Array.from({ length: 6 }, (_, i) => `unit ${i}`), { page } = await look(memory(...units));
  // Six units take two turns of as many as are asked at once.
  await pass(4_100);
  expect(page.getCurrentResult().isError).toBe(true);
  await pass(60_000);
  // The round, the one that was taken up as each of it failed, and what asks whether there is anything before; three times each.
  expect(nora.shapes.length).toBeLessThanOrEqual(3 * (2 * SLICES + 1 + units.length));
});

test("that somebody may not read a part is not asked over, and what came before that stays and is said to lack something", async () => {
  nora.begin([...matter(), said("older", 40)]);
  nora.shut = 0;
  const { page, held } = await look();
  const shapes = nora.shapes.length;
  await pass(30_000);
  expect([page.getCurrentResult().isError, nora.shapes.length, held.graph.get().whole, held.back.get(), !!held.graph.get().of("older")]).toEqual([false, shapes, false, false, false]);
});

test("what is still open is there however old it is, and what it rests on is read when it is opened", async () => {
  const old = matter().map((r) => ({ ...r, at: new Date(Date.parse(r.at!) - day(300) * 3_600_000).toISOString() }));
  nora.begin([...old, said("today", 0.1)]);
  const { held } = await look();
  const { knots, going, of } = held.graph.get();
  expect(ids(knots)).toEqual(["aim", "step", "today"]);
  expect(ids(going)).toEqual(["aim", "step"]);
  await held.follow(of("aim")!, 4);
  expect(ids(of("aim")!.before.map((l) => l.from))).toEqual(["belief"]);
  expect(ids(of("talk")!.before.map((l) => l.from))).toEqual(["asked", "agreed"]);
  expect(held.graph.get().knots).toBe(knots);
});

test("the row whose address was opened is there after one answer, with what it rests on after the next, before any question of the months, and takes its place in the picture", async () => {
  nora.begin(matter());
  Object.assign(nora, { takes: 200, lag: () => 12_000 });
  const client = memory(), page = new QueryObserver(client, graphQuery("ben", "talk"));
  page.subscribe(() => {});
  await pass(201);
  const held = client.getQueryData(openingQuery.queryKey)!(), k = held.graph.get().of("talk")!;
  expect([k.read, nora.shapes.length]).toEqual([true, 0]);
  await pass(249);
  expect([ids(k.before.map((l) => l.from)), k.before.every((l) => l.from.read)]).toEqual([["asked", "agreed"], true]);
  expect(page.getCurrentResult().data).toBeUndefined();
  await pass(60_000);
  const { of, knots } = page.getCurrentResult().data!.graph.get();
  expect([page.getCurrentResult().data === held, of("talk") === k, knots.length]).toEqual([true, true, 6]);
  // Where it would stand had it come with the others.
  const { page: whole } = await look();
  await pass(60_000);
  const anew = whole.getCurrentResult().data!.graph.get();
  for (const id of ["talk", "asked"]) expect([of(id)!.y, of(id)!.z]).toEqual([anew.of(id)!.y, anew.of(id)!.z]);
});

test("a row whose address was opened and that does not answer keeps the picture waiting for a moment only", async () => {
  nora.begin(matter());
  nora.silent = "words";
  const client = memory(), page = new QueryObserver(client, graphQuery("ben", "talk"));
  page.subscribe(() => {});
  await pass(2_000);
  expect(ids(page.getCurrentResult().data!.graph.get().knots)).toContain("aim");
});

test("older rows join at the far end, and nothing that was there moves", async () => {
  const cleo = { id: "cleo", name: "Cleo" };
  const early = [said("early", 70), row("hers", "item", "message", day(65), { by: "cleo", people: [cleo] }), row("their plan", "claim", "situation", day(64), { state: "settled", people: [cleo], lines: line("cites", "hers") })];
  nora.begin([...matter(), said("first", 50), row("recalls", "claim", "fact", day(40), { state: "current", people: [cleo], lines: line("cites", "early") }), ...early]);
  const { held } = await look();
  const was = held.graph.get(), places = was.knots.map((k) => ({ k, at: [k.t, k.y, k.z] })), lines = was.layers[1];
  held.earlier(-20);
  await pass(1);
  expect(held.graph.get()).toBe(was);
  held.earlier(-45);
  await pass(1);
  const now = held.graph.get();
  expect(ids(now.knots)).toEqual(["early", "hers", "their plan", "first", "recalls", "asked", "agreed", "talk", "belief", "aim", "step"]);
  for (const { k, at } of places) expect([now.of(k.row.id), [k.t, k.y, k.z]]).toEqual([k, at]);
  expect(now.lanes).toBe(was.lanes);
  expect(now.lanes.map((l) => l.by)).toEqual(["ben", "ann", null, "nora"]);
  expect(Math.floor(now.of("hers")!.z)).toBe(2);
  // What was drawn is not even drawn anew, and the line between the two parts comes with the older one.
  expect(now.layers[1]).toBe(lines);
  expect(now.layers).toHaveLength(was.layers.length + 1);
  expect(ids(now.of("recalls")!.before.map((l) => l.from))).toEqual(["early"]);
  expect(now.layers.at(-1)!.marks.length).toBe(3 * markSize);
  expect(now.layers.at(-1)!.lines.length).toBe(2 * lineSize);
});

test("it goes back a year at most, a part at a time, and asks once whether there is anything before", async () => {
  nora.begin([said("today", 0.1), said("old", 200), said("older", 355), said("too old", 400)]);
  const { held } = await look();
  expect(held.graph.get().since).toBe(-WINDOW);
  held.earlier(-1_000);
  await pass(1);
  expect(ids(held.graph.get().knots)).toEqual(["older", "old", "today"]);
  nora.begin([said("today", 0.1)]);
  const { held: young } = await look();
  const shapes = nora.shapes.length;
  young.earlier(-1_000);
  await pass(1);
  expect(nora.shapes.length).toBe(shapes);
});

test("a read of older months ends where the newer ones begin", async () => {
  nora.begin([said("today", 0.1), said("old", 100)]);
  const { held } = await look();
  nora.shapes = [];
  held.earlier(-45);
  await pass(1);
  expect(nora.shapes.map((a) => ("until" in a ? a.until : null)).toSorted().at(-1)).toBe(hours(-day(WINDOW)));
  expect(nora.shapes).toHaveLength(SLICES);
});

test("once one part of a stretch cannot be read nobody asks for the rest of it", async () => {
  nora.begin(matter());
  nora.shut = day(30);
  const units = Array.from({ length: 6 }, (_, i) => `unit ${i}`);
  nora.units = Object.fromEntries(nora.rows.map((r) => [r.id, "unit 0"]));
  await look(memory(...units));
  await pass(100);
  // The two newest slices and what is open, and beside those only what was out already.
  expect(nora.shapes.length).toBeLessThanOrEqual(3 * units.length + OUT);
});

test("no row is asked for its words twice, nor more of them at a time than may be", async () => {
  nora.begin([...Array.from({ length: 130 }, (_, i) => said(`said-${i}`, i / 4)), ...Array.from({ length: 70 }, (_, i) => row(`held-${i}`, "claim", "fact", i, { state: "current" }))]);
  const { held } = await look();
  const { knots } = held.graph.get();
  nora.takes = 100;
  held.say(knots.slice(0, 80), false);
  held.say(knots.slice(40, 120));
  held.say(knots.slice(20, 110), false);
  // While the first answers are on their way, and once they came.
  await pass(50);
  held.say(knots.slice(0, 120));
  await pass(1_000);
  held.say(knots);
  held.say(knots, false);
  await pass(1_000);
  expect(asked().toSorted()).toEqual(ids(knots).toSorted());
  expect(Math.max(...nora.words.map((w) => w.length))).toBe(50);
  expect(nora.words.length).toBeLessThanOrEqual(6);
});

test("words that are not there yet are not taken for words that stay in a direct room", async () => {
  nora.begin([row("private", "item", "message", 3, { by: "ann", room: null, text: null, words: "direct_room" })]);
  const { held } = await look();
  const k = held.graph.get().of("private")!;
  expect(wordsOf(k)).toBe("…");
  held.say([k]);
  await pass(50);
  expect(wordsOf(k)).toMatch(/private/);
  // Nor are they once the shape was read again, which says nothing about words.
  await held.renew();
  await pass(100);
  expect([k.row.words, wordsOf(k)]).toEqual(["direct_room", expect.stringMatching(/private/)]);
});

test("what came with the words of a row stays when the shape is read again", async () => {
  const given = { title: "Friday", of: "asked", emoji: "❤️", replies: 2, reactions: 1, before: { title: "Thursday", summary: null, text: "words", due_at: null, written_at: null } };
  nora.begin([row("asked", "item", "message", 4, { by: "ann" }), row("heart", "item", "reaction", 3, { by: "ben", text: "words of asked", words: "sent", ...given })]);
  const { held } = await look(), k = held.graph.get().of("heart")!;
  held.say([k]);
  await pass(50);
  expect(k.row).toMatchObject(given);
  await held.renew();
  await pass(100);
  expect(k.row).toMatchObject(given);
});

test("a row that may not be seen any more leaves no trace, and nobody asks for it again", async () => {
  nora.begin(matter());
  const { held } = await look();
  await pass(50);
  nora.rows = nora.rows.filter((r) => r.id !== "talk");
  const before = held.graph.get();
  held.say(before.knots);
  await pass(50);
  const now = held.graph.get();
  expect(now.of("talk")).toBeUndefined();
  expect(ids(now.knots)).toEqual(["asked", "agreed", "belief", "aim", "step"]);
  expect(now.of("belief")!.row.lines).toEqual([]);
  expect([...now.of("belief")!.before, ...now.of("asked")!.after]).toEqual([]);
  expect(now.layers[1]!.lines.length).toBeLessThan(before.layers[1]!.lines.length);
  const count = asked().length;
  await held.follow(now.of("belief")!, 2);
  expect(await held.one("talk")).toBeNull();
  expect([asked().length, nora.ones]).toEqual([count, ["talk"]]);
});

test("a read that fails is said to, and asked again after a while, but only while somebody looks", async () => {
  nora.begin(matter());
  const { held, leave } = await look();
  nora.silent = "words";
  held.hers();
  await pass(100);
  expect([held.trouble.get(), nora.words.length]).toEqual([1, 1]);
  nora.silent = null;
  await pass(5_000);
  expect(held.trouble.get()).toBe(0);
  expect(held.graph.get().of("belief")!.read).toBe(true);
  nora.silent = "words";
  held.say(held.graph.get().knots);
  await pass(100);
  leave();
  const count = nora.words.length;
  await pass(60_000);
  expect(nora.words.length).toBe(count);
});

test("it waits longer after each read that failed, up to a minute, and not at all in a tab nobody sees", async () => {
  nora.begin(matter());
  nora.silent = "words";
  (await look()).held.hers();
  const at: number[] = [];
  for (let s = 0; s <= 200; s++) { while (at.length < nora.words.length) at.push(s); await pass(1_000); }
  expect(at.slice(1).map((s, i) => s - at[i]!)).toEqual([5, 10, 20, 40, 60, 60]);
  const hidden = vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  await pass(600_000);
  expect(nora.words).toHaveLength(at.length);
  nora.silent = null;
  hidden.mockRestore();
  document.dispatchEvent(new Event("visibilitychange"));
  await pass(1);
  expect(nora.words).toHaveLength(at.length + 1);
});

test("who comes back has what was read at once, and what became of it when it was read again", async () => {
  nora.begin(matter());
  const { client, leave, held } = await look();
  held.say(held.graph.get().knots);
  await pass(100);
  const place = held.graph.get().of("aim")!, at = [place.t, place.y, place.z];
  leave();
  await pass(3_600_000);
  nora.rows = [...nora.rows.map((r): Holding => (r.id === "aim" ? { ...r, state: "ended", ending: "achieved", ended_at: hours(0.8), lines: [...r.lines, ...line("closed_by", "thanks")] } : r)), row("thanks", "item", "message", -0.8, { by: "ann" })];
  nora.words = [];
  const again = new QueryObserver(client, graphQuery("ben"));
  expect(again.getCurrentResult().data).toBe(held);
  left.push(again.subscribe(() => {}));
  await pass(50);
  // The words of what did not change are not read again.
  expect(asked()).toEqual(["aim"]);
  const now = held.graph.get();
  expect(now.of("aim")).toBe(place);
  expect([place.t, place.y, place.z]).toEqual(at);
  expect(place.row).toMatchObject({ ending: "achieved", text: "words of aim" });
  expect(now.of("step")!.row.text).toBe("words of step");
  expect(ids(place.after.map((l) => l.to))).toEqual(["step", "thanks"]);
  expect(ids(now.knots).at(-1)).toBe("thanks");
  expect(now.present).toBeCloseTo(1 / 24, 3);
  // Nor are those of what changed, once they were.
  await pass(60_000);
  await held.renew();
  await pass(50);
  expect(asked().filter((id) => id === "aim")).toEqual(["aim"]);
});

test("nothing one person read is there for the next, nor kept on the device", async () => {
  nora.begin(matter());
  const first = await look();
  first.held.say(first.held.graph.get().knots);
  await pass(100);
  first.leave();
  nora.begin([row("hers", "item", "message", 2, { by: "ann" })]);
  const second = await look(memory(), "ann");
  await pass(100);
  expect(ids(second.held.graph.get().knots)).toEqual(["hers"]);
  expect(["asked", "belief"].map((id) => second.held.graph.get().of(id))).toEqual([undefined, undefined]);
  expect([localStorage.length, sessionStorage.length]).toEqual([0, 0]);
});

test("what was let go of because less may be seen is gone at once and read from the start", async () => {
  nora.begin(matter());
  const { client, page, held } = await look();
  nora.rows = [];
  const reset = client.resetQueries({ queryKey: ["graph"] });
  expect(page.getCurrentResult().data).toBeUndefined();
  await pass(50);
  await reset;
  const now: Held = page.getCurrentResult().data!;
  expect(now).not.toBe(held);
  expect(now.graph.get().knots).toEqual([]);
  // Whoever says something first after that has a strip of their own.
  nora.rows = [said("hello", 0)];
  await now.renew();
  expect(now.graph.get().lanes.map((l) => l.by)).toEqual(["ben", "ann", null, "nora"]);
});

/** All that is drawn, whichever layer it is in. */
const drawn = ({ layers, air }: Graph) => [...layers, air].flatMap(({ lines, marks }) => [[lines, lineSize] as const, [marks, markSize] as const].flatMap(([all, size]) => Array.from({ length: all.length / size }, (_, i) => all.slice(i * size, (i + 1) * size).join()))).toSorted();
const readings = () => nora.shapes.filter((a) => "open" in a).length;

test("an answer in part takes nothing away: that something is missing is said, and it is asked for again", async () => {
  nora.begin(matter());
  const { held } = await look();
  nora.lacks = ["belief"];
  nora.rows = nora.rows.filter((r) => r.id !== "talk");
  held.say(held.graph.get().knots);
  await pass(100);
  const { of } = held.graph.get();
  expect(["talk", "belief", "aim"].map((id) => of(id)?.read)).toEqual([false, false, true]);
  expect([held.graph.get().whole, nora.words.at(-1)]).toEqual([false, ["talk", "belief"]]);
  nora.lacks = [];
  await pass(5_000);
  // Only now is it known which of the two is not there any more.
  expect([held.graph.get().whole, of("belief")!.read, of("talk"), ids(of("aim")!.before.map((l) => l.from))]).toEqual([true, true, undefined, ["belief"]]);
});

test("rows that come a few at a time all come, and none is lost on the way", async () => {
  nora.begin(matter());
  const { held } = await look();
  nora.gives = 2;
  held.say(held.graph.get().knots);
  await pass(100);
  expect(held.graph.get().knots.map((k) => [k.row.id, k.read])).toEqual(matter().map((r) => [r.id, true]));
  expect(held.graph.get().whole).toBe(true);
});

test("a row read alone says which unit it is of, and what it rests on is read there", async () => {
  const old = matter().slice(0, 4).map((r) => ({ ...r, at: new Date(Date.parse(r.at!) - day(300) * 3_600_000).toISOString() }));
  nora.begin([said("today", 0.1), ...old]);
  nora.units = Object.fromEntries(old.map((r) => [r.id, "other"]));
  const { held } = await look(memory("unit", "other"));
  const k = (await held.one("belief"))!;
  await held.follow(k, 2);
  expect([k.unit, ids(k.before.map((l) => l.from)), ids(k.before[0]!.from.before.map((l) => l.from))]).toEqual(["other", ["talk"], ["asked", "agreed"]]);
});

test("everything a row leads down to is read, however much it is", async () => {
  const far = Array.from({ length: 60 }, (_, i) => said(`far-${i}`, 200 + i / 10));
  nora.begin([...far, row("sum", "claim", "fact", 5, { state: "current", lines: line("cites", ...far.map((r) => r.id), "never sent") })]);
  const { held } = await look();
  const k = held.graph.get().of("sum")!;
  await held.follow(k, 1);
  expect(k.before).toHaveLength(60);
  expect(Math.max(...nora.words.map((w) => w.length))).toBe(50);
  await held.follow(k, 1);
  expect(asked().filter((id) => id === "never sent")).toHaveLength(1);
});

test("what is shown becomes true again: what was let go of goes with its words, what changed changes, and nothing moves", async () => {
  // Some of it is in the months that joined later, one part after another.
  const more = [said("hello", 1), said("early", 200), said("old word", 100), row("doubted", "claim", "fact", day(39), { state: "current", confidence: "high", lines: line("cites", "old word", "asked") }), row("leans", "claim", "trait", day(38), { state: "current", confidence: "medium", lines: line("draws_on", "doubted") }), said("far", 300)];
  nora.begin([...matter(), ...more]);
  const { client, held } = await look();
  held.earlier(-170);
  held.say(held.graph.get().knots);
  await held.one("far");
  await pass(100);
  const was = held.graph.get(), places = was.knots.map((k) => ({ k, at: [k.t, k.y, k.z] })), { of } = was;
  nora.rows = [...nora.rows.filter((r) => !["belief", "asked", "far"].includes(r.id)).map((r): Holding => ({
    ...r, lines: r.lines.filter((l) => !["belief", "asked", "old word"].includes(l.to)),
    ...(r.id === "doubted" && { state: "disputed", text: "other words" }),
    ...(r.id === "leans" && { lines: line("draws_on", "doubted", "early") }),
  })), said("late", 110)];
  // The stream of notices opened again.
  void client.invalidateQueries();
  await pass(100);
  const now = held.graph.get();
  expect(ids(now.knots)).toEqual(["early", "late", "old word", "doubted", "leans", "hello", "agreed", "talk", "aim", "step"]);
  expect(["belief", "asked", "far"].map(of)).toEqual([undefined, undefined, undefined]);
  expect(of("doubted")!.row).toMatchObject({ state: "disputed", text: "other words" });
  expect([of("doubted")!.before, of("old word")!.after, of("aim")!.before]).toEqual([[], [], []]);
  for (const { k, at } of places) if (of(k.row.id)) expect([of(k.row.id), [k.t, k.y, k.z]]).toEqual([k, at]);
  // It is drawn as it would be for somebody who opens it now.
  vi.setSystemTime(NOW);
  const { held: anew } = await look();
  anew.earlier(-170);
  await pass(100);
  expect(drawn(now)).toEqual(drawn(anew.graph.get()));
});

test("a reading in part takes nothing away, and is made again though nobody gives notice", async () => {
  nora.begin(matter());
  const { held } = await look();
  await pass(100);
  nora.lacks = ["belief", "asked"];
  nora.rows = nora.rows.map((r) => (r.id === "talk" ? { ...r, lines: [] } : r));
  await held.renew();
  await pass(100);
  const { of } = held.graph.get();
  expect([held.graph.get().whole, !!of("belief"), ids(of("talk")!.before.map((l) => l.from))]).toEqual([false, true, ["asked", "agreed"]]);
  nora.lacks = [];
  await pass(120_000);
  expect([held.graph.get().whole, ids(of("aim")!.before.map((l) => l.from)), of("talk")!.before]).toEqual([true, ["belief"], []]);
  const count = readings();
  await pass(400_000);
  expect(readings()).toBe(count);
});

test("however many notices come it is read about once a minute, never twice at once, and once more after the last", async () => {
  nora.begin(matter());
  const { client, held } = await look();
  const notice = () => void client.invalidateQueries({ queryKey: ["graph"] });
  notice();
  await pass(1);
  expect(readings()).toBe(2);
  for (let s = 0; s < 300; s++) { notice(); await pass(1_000); }
  expect(readings()).toBeGreaterThanOrEqual(6);
  expect(readings()).toBeLessThanOrEqual(7);
  nora.rows = nora.rows.filter((r) => r.id !== "belief");
  notice();
  await pass(61_000);
  expect(held.graph.get().of("belief")).toBeUndefined();
  const count = readings();
  await pass(200_000);
  expect(readings()).toBe(count);
  // One that takes longer than that, page after page, is not begun anew, and what was said meanwhile is read after it.
  Object.assign(nora, { page: 2, takes: 70_000 });
  notice();
  for (let s = 0; s < 135; s++) { await pass(1_000); notice(); }
  expect(readings()).toBe(count + 1);
  await pass(600_000);
  expect(readings()).toBe(count + 2);
});

test("a row that is opened is read again at once, however short a while ago that was", async () => {
  nora.begin(matter());
  const { held } = await look();
  await held.renew();
  const k = (await held.one("belief"))!, was = drawn(held.graph.get());
  nora.rows = nora.rows.map((r): Holding => (r.id === "belief" ? { ...r, state: "disputed" } : r));
  expect(await held.one("belief")).toBe(k);
  expect([k.row.state, nora.ones, ids(k.after.map((l) => l.to))]).toEqual(["disputed", ["belief", "belief"], ["aim"]]);
  expect(drawn(held.graph.get())).not.toEqual(was);
});

test("a busy group is read a few pages at a time, whichever unit they are of: a small one of the newest days first, then large ones", async () => {
  nora.begin(Array.from({ length: 3_000 }, (_, i) => said(`said-${i}`, i / 60)));
  nora.units = Object.fromEntries(nora.rows.filter((_, i) => i % 3 === 0).map((r) => [r.id, "other"]));
  nora.takes = 10;
  const { page } = await look(memory("unit", "other"));
  await pass(2_000);
  expect(page.getCurrentResult().data!.graph.get().knots).toHaveLength(3_000);
  const pages = nora.shapes.filter((a) => "since" in a && a.limit > 1), newest = pages.filter((a) => "since" in a && !a.until && !a.cursor);
  expect([nora.most, newest.length, newest.every((a) => a.limit === 125), pages.filter((a) => !newest.includes(a)).every((a) => a.limit === 1_000)]).toEqual([OUT, 2, true, true]);
});

test("a large page without room for all lines of its rows is asked for again as small ones, and no line is missing", async () => {
  const said30 = Array.from({ length: 30 }, (_, i) => said(`m-${i}`, 20 + i / 100));
  nora.begin([...said30, ...Array.from({ length: 400 }, (_, i) => row(`c-${i}`, "aggregate", "exchange", day(18) + i / 100, { lines: line("cites", ...said30.map((r) => r.id)) }))]);
  const { held } = await look();
  await pass(100);
  const { of, whole } = held.graph.get();
  expect([Array.from({ length: 400 }, (_, i) => of(`c-${i}`)!.before.length).every((n) => n === 30), whole]).toEqual([true, true]);
});

test("a large page that lacks something no smaller one has either is not read again as small ones", async () => {
  nora.begin(Array.from({ length: 600 }, (_, i) => said(`said-${i}`, 20 + i / 100)));
  nora.lacks = ["said-300"];
  const { held } = await look();
  const large = nora.shapes.filter((a) => "since" in a && a.until && a.limit > 1);
  expect([held.graph.get().whole, large.length, large.every((a) => a.limit === 1_000 && !a.cursor)]).toEqual([false, SLICES - 1, true]);
});

test("a row with more lines than one may have keeps those it had, and nothing else is taken to be missing", async () => {
  const many = Array.from({ length: 80 }, (_, i) => said(`m-${i}`, 2 + i / 100));
  nora.begin([...many, row("long", "aggregate", "exchange", day(1), { lines: line("cites", ...many.map((r) => r.id)) }), ...matter()]);
  const { held } = await look();
  const { of } = held.graph.get(), long = of("long")!;
  expect([long.before.length, held.graph.get().whole]).toEqual([64, true]);
  // Another 64 of them come the next time, and one line of a row that is not cut goes.
  nora.rows = nora.rows.map((r) => (r.id === "long" ? { ...r, lines: r.lines.toReversed() } : r.id === "talk" ? { ...r, lines: line("cites", "asked") } : r));
  await held.renew();
  await pass(100);
  expect([long.before.length, ids(of("talk")!.before.map((l) => l.from)), held.graph.get().whole]).toEqual([80, ["asked"], true]);
  await held.one("long");
  expect(long.before.length).toBe(80);
  // Nor is it asked for again and again, though the answer is never complete.
  held.say([long, of("m-3")!]);
  await pass(100);
  const count = readings(), words = nora.words.length;
  await pass(400_000);
  expect([readings(), nora.words.length, long.read]).toEqual([count, words, true]);
});

test("a row that is gone is known to be, though another in the same answer lacks some of its lines", async () => {
  nora.begin([row("long", "aggregate", "exchange", 5, { lines: line("cites", ...Array.from({ length: 70 }, (_, i) => `m-${i}`)) }), ...matter()]);
  const { held } = await look();
  await pass(100);
  nora.rows = nora.rows.filter((r) => r.id !== "talk");
  held.say(held.graph.get().knots);
  await pass(100);
  expect([held.graph.get().of("talk"), held.graph.get().of("long")!.read, held.graph.get().whole]).toEqual([undefined, true, true]);
});

test("with nothing in the last months it goes further back by itself, as far as the first that there is", async () => {
  nora.begin([said("spring", 200), said("winter", 340)]);
  const { held } = await look();
  await pass(100);
  expect([ids(held.graph.get().knots), held.graph.get().since]).toEqual([["spring"], -4 * WINDOW]);
  nora.begin([]);
  const { held: none } = await look();
  await pass(100);
  expect([none.graph.get().knots, none.graph.get().since]).toEqual([[], -FARTHEST]);
});

test("while nothing of what alone is looked at is there it goes further back by itself, no further than the first of it", async () => {
  nora.begin([said("today", 1), said("hers", 130, { by: "cleo" }), said("older", 350)]);
  const { held } = await look();
  expect(held.graph.get().since).toBe(-WINDOW);
  held.only((r) => r.by === "cleo");
  await pass(100);
  expect([held.graph.get().of("hers")!.faint, held.graph.get().since]).toEqual([false, -3 * WINDOW]);
  held.only((r) => r.by === "nobody");
  await pass(100);
  expect(held.graph.get().since).toBe(-FARTHEST);
});

test("with nothing to look at it goes on further back though a read failed and whoever looked left", async () => {
  nora.begin([said("spring", 200)]);
  nora.takes = 1_000;
  const { client, held, leave } = await look();
  await pass(3_500);
  const at = client.getQueryData<Held>(["graph"])!;
  expect([held, at.graph.get().knots, at.back.get()]).toEqual([undefined, [], true]);
  nora.silent = "shapes";
  await pass(1_000);
  leave();
  await pass(10_000);
  expect([at.graph.get().knots, at.back.get()]).toEqual([[], false]);
  nora.silent = null;
  await look(client);
  expect(at.back.get()).toBe(true);
  await pass(5_000);
  expect([ids(at.graph.get().knots), at.back.get()]).toEqual([["spring"], false]);
});

test("it goes further back once the only row of the last months is not there any more", async () => {
  nora.begin([said("today", 0.1), said("spring", 200)]);
  const { held } = await look();
  nora.rows = nora.rows.slice(1);
  held.say(held.graph.get().knots);
  await pass(100);
  expect([ids(held.graph.get().knots), held.back.get()]).toEqual([["spring"], false]);
});

test("the words of what was said in a room are read again once something there was changed or taken back", async () => {
  const kitchen = { id: "kitchen", name: "Kitchen" };
  nora.begin([said("regretted", 2), said("elsewhere", 2, { room: kitchen }), ...matter()]);
  const { held } = await look();
  held.say(held.graph.get().knots);
  await pass(100);
  nora.words = [];
  nora.rows = [...nora.rows.map((r): Holding => (r.id === "regretted" ? { ...r, text: null, words: "none" } : r)), row("sorry", "item", "removal", -0.01)];
  await pass(60_000);
  await held.renew();
  await pass(100);
  expect(held.graph.get().of("regretted")!.row.text).toBeNull();
  expect(asked().toSorted()).toEqual(["agreed", "asked", "regretted"]);
  // Once, for it stays taken back.
  await pass(60_000);
  await held.renew();
  await pass(100);
  expect(asked()).toHaveLength(3);
});

test("words that were on their way when they were taken back do not stay", async () => {
  nora.begin([said("regretted", 2), ...matter()]);
  const { held } = await look();
  nora.takes = 5_000;
  held.say(held.graph.get().knots);
  const opened = held.one("regretted");
  await pass(100);
  nora.takes = 0;
  nora.rows = [...nora.rows.map((r): Holding => (r.id === "regretted" ? { ...r, text: null, words: "none" } : r)), row("sorry", "item", "removal", -0.01)];
  await held.renew();
  const { of } = held.graph.get(), seen = new Set<string | null>();
  held.came.subscribe(() => seen.add(of("regretted")!.row.text));
  await pass(5_000);
  // Not even for a moment.
  expect([...seen]).toEqual([null]);
  expect([of("regretted")!.read, of("regretted")!.row.text, of("agreed")!.row.text, (await opened)!.row.text]).toEqual([true, null, "words of agreed", null]);
  expect(ids(held.graph.get().knots)).toContain("regretted");
  // Each of them twice and no more.
  const count = [nora.words.length, nora.ones.length];
  await pass(120_000);
  expect([asked().filter((id) => id === "regretted").length, nora.ones, [nora.words.length, nora.ones.length]]).toEqual([2, ["regretted", "regretted"], count]);
});

/** A message without the words that were taken back, and the removal that says so. */
const takeBack = (id: string, room?: Holding["room"]) => { nora.rows = [...nora.rows.map((r): Holding => (r.id === id ? { ...r, text: null, words: "none" } : r)), row(`${id} is gone`, "item", "removal", -0.01, { ...(room && { room }) })]; };

test("words that came do not stay when they are taken back while others of the same question are still asked for", async () => {
  const kitchen = { id: "kitchen", name: "Kitchen" };
  nora.begin([said("first", 2), said("second", 2, { room: kitchen })]);
  const { held } = await look(), { of } = held.graph.get();
  nora.takes = 2_000;
  held.say(held.graph.get().knots);
  await pass(100);
  nora.takes = 0;
  takeBack("first");
  await held.renew();
  // The answer comes, with the words of one of them, and the other is asked for again, which takes long.
  nora.takes = 100_000;
  await pass(2_000);
  nora.takes = 0;
  expect([of("first")!.read, of("second")!.row.text]).toEqual([false, "words of second"]);
  takeBack("second", kitchen);
  await pass(60_000);
  await held.renew();
  await pass(60_000);
  expect([of("first")!.row.text, of("second")!.row.text, of("second")!.read]).toEqual([null, null, true]);
});

test("words from beyond the picture do not stay when they come while the removal is being read", async () => {
  nora.begin([said("long ago", 300), row("recalls", "claim", "fact", 5, { state: "current", lines: line("cites", "long ago") })]);
  const { held } = await look(), { of } = held.graph.get();
  nora.takes = 500;
  void held.follow(of("recalls")!, 1);
  await pass(100);
  takeBack("long ago");
  nora.takes = 1_000;
  void held.renew();
  await pass(500);
  expect(of("long ago")!.row.text).toBe("words of long ago");
  await pass(3_000);
  expect(of("long ago")!.row.text).toBeNull();
});

test("a row that is opened again after its words were taken back does not take the answer that was on its way", async () => {
  nora.begin([said("regretted", 2)]);
  const { held } = await look(), seen = new Set<string | null>();
  nora.takes = 5_000;
  void held.one("regretted");
  await pass(100);
  nora.takes = 0;
  takeBack("regretted");
  await held.renew();
  held.came.subscribe(() => seen.add(held.graph.get().of("regretted")!.row.text));
  void held.one("regretted");
  await pass(6_000);
  expect([...seen]).toEqual([null]);
});

test("who asks again what a row leads down to, after that was taken back, does not get the answer that was on its way", async () => {
  nora.begin([said("long ago", 300), row("recalls", "claim", "fact", 5, { state: "current", lines: line("cites", "long ago") })]);
  const { held } = await look(), { of } = held.graph.get(), seen = new Set<string | null | undefined>();
  nora.takes = 5_000;
  void held.follow(of("recalls")!, 1);
  await pass(100);
  nora.takes = 0;
  takeBack("long ago");
  await held.renew();
  held.came.subscribe(() => seen.add(of("long ago")?.row.text));
  void held.follow(of("recalls")!, 1);
  await pass(6_000);
  expect([...seen]).toEqual([null]);
});

test("words that were taken back are read again for who comes back, when that failed until they left", async () => {
  nora.begin([said("regretted", 2), ...matter()]);
  const { client, held, leave } = await look(), { of } = held.graph.get();
  held.say(held.graph.get().knots);
  await pass(100);
  takeBack("regretted");
  nora.silent = "words";
  await held.renew();
  await pass(100);
  leave();
  // It comes due while nobody looks, and nothing is asked until somebody does.
  await pass(5_000);
  nora.silent = null;
  nora.words = [];
  await pass(30_000);
  expect([asked(), of("regretted")!.row.text]).toEqual([[], "words of regretted"]);
  await look(client);
  // The page asks for what is in view, which has its words.
  held.say(held.graph.get().knots.filter((k) => k.read));
  await pass(100);
  expect(of("regretted")!.row.text).toBeNull();
  await pass(120_000);
  expect(asked().filter((id) => id === "regretted")).toHaveLength(1);
});

test("older months that are refused are asked for about once a minute, however many notices come", async () => {
  nora.begin([said("spring", 200)]);
  nora.shut = day(91);
  const { client, held } = await look();
  const older = () => nora.shapes.filter((a) => "until" in a && a.limit > 1 && a.until! <= hours(-nora.shut)).length, count = older();
  for (let s = 0; s < 55; s++) { void client.invalidateQueries({ queryKey: ["graph"] }); await pass(1_000); }
  expect([count > 0, older()]).toEqual([true, count]);
  nora.shut = Infinity;
  await pass(10_000);
  void client.invalidateQueries({ queryKey: ["graph"] });
  await pass(100);
  expect(ids(held.graph.get().knots)).toEqual(["spring"]);
});

test("that rows were stepped over, with none to show, does not say that there is nothing before", async () => {
  nora.begin([said("today", 0.1)]);
  nora.whole = false;
  const { held } = await look();
  expect([held.graph.get().since, held.graph.get().whole]).toEqual([-WINDOW, false]);
});

test("what no notice tells of comes by itself in ten minutes, but only while somebody looks", async () => {
  nora.begin(matter());
  const { held, leave } = await look();
  nora.rows = [...nora.rows, said("just now", 0)];
  await pass(500_000);
  expect(held.graph.get().of("just now")).toBeUndefined();
  await pass(110_000);
  expect(held.graph.get().of("just now")).toBeDefined();
  leave();
  const count = readings();
  await pass(3_600_000);
  expect(readings()).toBe(count);
});

test("a question that Nora refuses is not asked again", async () => {
  nora.begin(matter());
  const { held } = await look();
  nora.refuses = true;
  await expect(held.one("belief")).rejects.toThrow();
  await pass(600_000);
  expect(nora.ones).toEqual(["belief"]);
});

test("the longer a reading takes the longer it rests, up to ten minutes", async () => {
  nora.begin(matter());
  const { held } = await look();
  await pass(100);
  nora.takes = 5_000;
  void held.renew();
  // Seven parts, four at a time.
  await pass(10_000);
  const count = readings();
  void held.renew();
  await pass(185_000);
  expect(readings()).toBe(count);
  await pass(10_000);
  expect(readings()).toBe(count + 1);
});
