import { InfiniteQueryObserver, onlineManager, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { calm } from "../shell/calm";
import { newCache } from "./cache";
import { listen, live } from "./changes";

class Stream {
  static CLOSED = 2;
  static OPEN = 1;
  static all: Stream[] = [];
  readyState = 1;
  onopen = () => {};
  onerror = () => {};
  onmessage = (_: { data: string }) => {};
  constructor(readonly url: string) { Stream.all.push(this); }
  close() { this.readyState = 2; }
  refused() { this.readyState = 2; this.onerror(); }
}
let hidden = false;
const look = (away: boolean) => { hidden = away; document.dispatchEvent(new Event("visibilitychange")); };
let client: QueryClient, stop: () => void;
const line = (id: string) => ["portal-lines"].concat(id);

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal("EventSource", Stream);
  Object.defineProperty(document, "hidden", { configurable: true, get: () => hidden });
  Stream.all = [];
  hidden = false;
  client = new QueryClient();
  client.setQueryData(line("a"), "said");
  client.setQueryData(["claims"], "held");
  stop = listen(client);
});
afterEach(() => { stop(); delete (globalThis as { noraAsked?: object }).noraAsked; vi.restoreAllMocks(); onlineManager.setOnline(true); vi.useRealTimers(); vi.unstubAllGlobals(); });
const notice = (kind = "content_changed") => Stream.all[0]!.onmessage({ data: JSON.stringify({ contract: "graph", collection: "messages", kind }) });
const stale = (key: string[]) => client.getQueryState(key)?.isInvalidated;

test("a notice makes only what it names be read again, and what may no longer be seen goes at once", () => {
  const [stream] = Stream.all;
  stream!.onmessage({ data: '{"contract":"graph","collection":"messages","kind":"content_changed"}' });
  expect([stale(line("a")), stale(["claims"]), client.getQueryData(line("a"))]).toEqual([true, false, "said"]);
  stream!.onmessage({ data: '{"contract":"graph","collection":"messages","kind":"access_changed"}' });
  expect(client.getQueryData(line("a"))).toBeUndefined();
  client.setQueryData(["claims"], "held");
  for (const data of ["not json", "{}", '{"contract":"graph","collection":"else","kind":"content_changed"}']) stream!.onmessage({ data });
  expect(client.getQueryData(["claims"])).toBe("held");
});

test("where somebody may see less, the pictures and what was learned of a face go at once, before anything is read again", () => {
  for (const key of ["pictures", "references"]) client.setQueryData([key, "unit"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"files","collection":"media","kind":"access_changed"}' });
  expect([client.getQueryData(["pictures", "unit"]), client.getQueryData(["references", "unit"])]).toEqual([undefined, "held"]);
  Stream.all[0]!.onmessage({ data: '{"contract":"files","collection":"references","kind":"access_changed"}' });
  expect(client.getQueryData(["references", "unit"])).toBeUndefined();
});

test("the files people sent go at once when fewer may be seen, those Nora made with whatever is lost, and both are read again on a notice of theirs", () => {
  const all = [["attachments", "unit", "r"], ["attachments", "one", "a"], ["files", "room", "r"], ["files", "a"]], tell = (collection: string, kind: string) => Stream.all[0]!.onmessage({ data: JSON.stringify({ contract: "files", collection, kind }) });
  const hold = () => { for (const key of all) client.setQueryData(key, "held"); };
  hold();
  tell("attachments", "content_changed");
  expect(all.map(stale)).toEqual([true, true, false, false]);
  tell("exports", "content_changed");
  expect(all.map(stale)).toEqual([true, true, true, true]);
  hold();
  tell("attachments", "access_changed");
  expect(all.map((key) => client.getQueryData(key))).toEqual([undefined, undefined, undefined, undefined]);
  hold();
  tell("documents", "access_changed");
  expect(all.map((key) => client.getQueryData(key))).toEqual(["held", "held", undefined, undefined]);
});

test("a notice of another picture has the pictures read again", () => {
  client.setQueryData(["pictures", "unit"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"files","collection":"media","kind":"content_changed"}' });
  expect([stale(["pictures", "unit"]), stale(["claims"])]).toEqual([true, false]);
});

test("a notice that a part of her is in another state has all of them read again", () => {
  client.setQueryData(["health", "parts"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"system","collection":"health","kind":"content_changed"}' });
  expect([stale(["health", "parts"]), stale(["claims"])]).toEqual([true, false]);
});

test("a notice that somebody changed how they are drawn, or who may be seen, has the people read again", () => {
  const all = [["people"], ["people", "a"], ["room-people", "r"], ["documents"]];
  for (const key of all) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"identities","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, true, false]);
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"identities","kind":"access_changed"}' });
  expect(all.map((key) => client.getQueryData(key))).toEqual([undefined, undefined, undefined, "held"]);
});

test("a notice about the rooms has them and who is in them read again, and one about places those alone", () => {
  const all = [["rooms"], ["rooms", "with", "a"], ["room-people", "r"], ["map", "places"], ["people"]];
  for (const key of all) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"rooms","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, true, false, false]);
  Stream.all[0]!.onmessage({ data: '{"contract":"presence","collection":"places","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, true, true, false]);
});

test("the places go at once when Nora says that fewer may be seen, as she does when somebody is in a group no more", () => {
  client.setQueryData(["map", "places"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"presence","collection":"places","kind":"access_changed"}' });
  expect(client.getQueryData(["map", "places"])).toBeUndefined();
});

test("the sums over somebody's days go with whatever else may not be seen any more", () => {
  for (const collection of ["positions", "places"]) {
    client.setQueryData(["statistics", "a", 7], "held");
    Stream.all[0]!.onmessage({ data: `{"contract":"presence","collection":"${collection}","kind":"access_changed"}` });
    expect(client.getQueryData(["statistics", "a", 7])).toBeUndefined();
  }
});

test("the graph is read again on a notice of what is held, and is let go of when less may be seen", () => {
  client.setQueryData(["graph"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"content_changed"}' });
  expect([stale(["graph"]), stale(["claims"]), stale(["rooms"]), client.getQueryData(["graph"])]).toEqual([true, true, undefined, "held"]);
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"access_changed"}' });
  expect(client.getQueryData(["graph"])).toBeUndefined();
});

test("a skill she learned is read again on a notice of what is held, and is let go of when less may be seen, but not those written for her", () => {
  const learned = ["skills", "learned", "unit"], authored = ["skills", "authored"];
  for (const key of [learned, authored]) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"content_changed"}' });
  expect([stale(learned), stale(authored), client.getQueryData(learned)]).toEqual([true, false, "held"]);
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"access_changed"}' });
  expect([client.getQueryData(learned), client.getQueryData(authored)]).toEqual([undefined, "held"]);
});

test("when less may be seen of anything, the conversation is read again and stands until then", () => {
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"content_changed"}' });
  expect(stale(line("a"))).toBe(false);
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"access_changed"}' });
  expect([stale(line("a")), client.getQueryData(line("a"))]).toEqual([true, "said"]);
});

test("when less may be seen of anything, what somebody looks after is read again and stands until then, so that the page can say what they lost", () => {
  client.setQueryData(["managed", "places"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"rooms","kind":"content_changed"}' });
  expect(stale(["managed", "places"])).toBe(false);
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"rooms","kind":"access_changed"}' });
  expect([stale(["managed", "places"]), client.getQueryData(["managed", "places"])]).toEqual([true, "held"]);
});

test("when what is given to somebody changes, what the one who looks after it reads of it is read again, and nothing else of theirs", async () => {
  const all = [["managed", "standing", "r"], ["managed", "holders", "u", ""], ["managed", "keepers", "u"], ["managed", "changes", "u", "p"], ["managed", "setup"]];
  for (const key of all) client.setQueryData(key, "held");
  for (const collection of ["changes", "people", "statements", "subjects"]) Stream.all[0]!.onmessage({ data: JSON.stringify({ contract: "management", collection, kind: "content_changed" }) });
  expect(all.map(stale)).toEqual([true, true, true, true, false]);
  // They name people, so a new name is read there as well.
  await vi.advanceTimersByTimeAsync(5_000);
  for (const key of all) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"management","collection":"identities","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, true, true, false]);
});

test("the days of the map go with whatever less may be seen, and no other notice has one that is over read again", () => {
  const day = ["map", "days", "2026-12-20", "stays"];
  client.setQueryData(day, "held");
  const tell = (kind: string) => Stream.all[0]!.onmessage({ data: JSON.stringify({ contract: "presence", collection: "positions", kind }) });
  tell("content_changed");
  Stream.all[0]!.onopen();
  expect([stale(day), client.getQueryData(day)]).toEqual([false, "held"]);
  tell("access_changed");
  expect(client.getQueryData(day)).toBeUndefined();
});

test("the threads are read again on a notice of theirs, the one that is open too, and nothing else is", () => {
  const all = [["threads", "unit"], ["thread", "a"], ["room-threads", "unit", "r"], ["map", "events"], ["offer", "o"], ["graph"], ["draft", "d"]];
  for (const key of all) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"threads","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, true, true, true, false, false]);
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"drafts","kind":"content_changed"}' });
  expect(stale(["draft", "d"])).toBe(true);
});

test("notices that come faster than a read takes do not keep it from ending, and the last of them is still read", async () => {
  let said = 0;
  const reads = vi.fn(async () => { const now = said; await new Promise((r) => setTimeout(r, 3_000)); return now; });
  const leave = new QueryObserver(client, { queryKey: line("b"), queryFn: reads, initialData: -1, staleTime: Infinity }).subscribe(() => {});
  for (said = 1; said <= 10; said += 1) { notice(); await vi.advanceTimersByTimeAsync(2_000); }
  expect(client.getQueryData(line("b"))).toBeGreaterThan(5);
  said = 10;
  await vi.advanceTimersByTimeAsync(6_000);
  expect(client.getQueryData(line("b"))).toBe(10);
  // One after another, not one for each notice, and none when nothing more came.
  expect(reads.mock.calls.length).toBeLessThan(10);
  said = 11;
  notice();
  await vi.advanceTimersByTimeAsync(3_000);
  expect(client.getQueryData(line("b"))).toBe(11);
  leave();
});

test("what changes while the first read is going on, or the one after a reset, is read as well", async () => {
  let said = 0;
  const leave = new QueryObserver(client, { queryKey: line("c"), queryFn: async () => { const now = said; await new Promise((r) => setTimeout(r, 3_000)); return now; } }).subscribe(() => {});
  for (const kind of ["content_changed", "access_changed"]) {
    if (kind === "access_changed") notice(kind);
    await vi.advanceTimersByTimeAsync(1_000);
    said += 1;
    notice();
    await vi.advanceTimersByTimeAsync(10_000);
    expect(client.getQueryData(line("c"))).toBe(said);
  }
  leave();
});

test("a notice after the page was left during a read does not hold the tab", async () => {
  const real = client.invalidateQueries.bind(client);
  // Without the limit a failure would go round for ever and never be told.
  const rounds = vi.spyOn(client, "invalidateQueries").mockImplementation((...of) => { if (rounds.mock.calls.length > 100) throw new Error("goes round without end"); return real(...of); });
  const leave = new QueryObserver(client, { queryKey: line("e"), queryFn: () => new Promise((r) => setTimeout(r, 3_000, 1)) }).subscribe(() => {});
  leave();
  notice();
  await vi.advanceTimersByTimeAsync(0);
  expect(rounds).toHaveBeenCalledTimes(1);
});

test("a notice does not drop the older lines that somebody is waiting for", async () => {
  const older = new InfiniteQueryObserver(client, { queryKey: line("d"), queryFn: async ({ pageParam }) => { await new Promise((r) => setTimeout(r, 3_000)); return pageParam; }, initialPageParam: 0, getNextPageParam: (last: number) => last + 1 });
  const leave = older.subscribe(() => {});
  await vi.advanceTimersByTimeAsync(3_000);
  void older.fetchNextPage();
  await vi.advanceTimersByTimeAsync(1_000);
  notice();
  await vi.advanceTimersByTimeAsync(20_000);
  expect(older.getCurrentResult().data?.pages).toEqual([0, 1]);
  leave();
});

test("a page that listens again reads again, and waits longer each time it is refused", () => {
  Stream.all[0]!.onopen();
  expect([live.get(), stale(line("a"))]).toEqual([true, true]);
  Stream.all[0]!.refused();
  expect(live.get()).toBe(false);
  vi.advanceTimersByTime(1_000);
  expect(Stream.all).toHaveLength(2);
  Stream.all[1]!.refused();
  vi.advanceTimersByTime(1_000);
  expect(Stream.all).toHaveLength(2);
  vi.advanceTimersByTime(1_000);
  expect(Stream.all).toHaveLength(3);
});

test("the first time, what was answered before the notices is read again once the page has what it shows, and what was answered after they began is not", () => {
  calm.set(false);
  Stream.all[0]!.onopen();
  expect([live.get(), stale(line("a")), stale(["claims"])]).toEqual([true, false, false]);
  vi.advanceTimersByTime(300);
  client.setQueryData(["claims"], "newer");
  calm.set(true);
  return vi.waitFor(() => expect([stale(line("a")), stale(["claims"])]).toEqual([true, false]));
});

/** The page as it is where the notices were opened, and the threads and positions asked for, before the app was there. */
async function before(told: string[] = [], who = "ines") {
  stop();
  vi.resetModules();
  const [{ listen: anew }, { askedEarly }, { writtenBy }, cache] = await Promise.all([import("./changes"), import("./early"), import("../conversation/unsent"), import("./cache")]);
  const now = Date.now(), source = new Stream("/v1/changes"), mine = cache.newCache(), THREADS = "/v1/graph/threads?unit=a", WHERE = "/v1/presence/positions";
  writtenBy(who);
  Object.assign(globalThis, { noraAsked: { who: "ines", at: now, turn: null, came: { [THREADS]: now - 300, [WHERE]: now - 100 }, stream: { source, opened: now - 200, told }, answers: { [THREADS]: Promise.resolve(new Response("early")), [WHERE]: Promise.resolve(new Response("early")) } } });
  const read = (path: string) => vi.fn(async () => (await (askedEarly({ method: "GET", url: location.origin + path }) ?? new Response("anew"))).text());
  const threads = read(THREADS), where = read(WHERE);
  mine.setQueryData(["claims", "a"], "held");
  const leave = [new QueryObserver(mine, { queryKey: ["threads", "a"], queryFn: threads }), new QueryObserver(mine, { queryKey: ["positions"], queryFn: where })].map((it) => it.subscribe(() => {}));
  const opened = Stream.all.length;
  stop = anew(mine);
  await vi.advanceTimersByTimeAsync(100);
  leave.forEach((off) => off());
  return { asked: [threads.mock.calls.length, where.mock.calls.length], has: [mine.getQueryData(["threads", "a"]), mine.getQueryData(["positions"])], source, more: Stream.all.length - opened, claims: mine.getQueryState(["claims", "a"])?.isInvalidated };
}

test("notices that were opened before the app was there are gone on with, and only what was answered before they came is read again", async () => {
  const { asked, has, more } = await before();
  expect([asked, has, more]).toEqual([[2, 1], ["anew", "early"], 0]);
});

test("what those notices said before the app was there counts, and nothing that was asked before them is shown", async () => {
  const { has, claims } = await before(['{"contract":"graph","collection":"holdings","kind":"content_changed"}']);
  expect([has, claims]).toEqual([["anew", "anew"], true]);
});

test("notices that were opened for somebody else are closed, and others opened", async () => {
  const { has, source, more } = await before([], "theo");
  expect([has, source.readyState, more]).toEqual([["anew", "anew"], Stream.CLOSED, 1]);
});

test("a notice takes away what was asked before the app was there and no part of the page has taken", () => {
  Object.assign(globalThis, { noraAsked: { answers: { a: 1 } } });
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"threads","kind":"access_changed"}' });
  expect((globalThis as { noraAsked?: object }).noraAsked).toEqual({ answers: {} });
});

test("once the page has what it shows, what came before the notices is taken by no later part of it, and nothing is once they began again", async () => {
  const has = () => Object.keys((globalThis as unknown as { noraAsked: { answers: object } }).noraAsked.answers), now = Date.now();
  Object.assign(globalThis, { noraAsked: { answers: { old: 1, young: 1, coming: 1 }, came: { old: now - 1, young: now + 1 } } });
  Stream.all[0]!.onopen();
  await vi.advanceTimersByTimeAsync(10);
  expect(has()).toEqual(["young", "coming"]);
  Stream.all[0]!.onopen();
  await vi.advanceTimersByTimeAsync(10);
  expect(has()).toEqual([]);
});

/** What is asked for on a page that shows this, with the cache as the portal has it. */
function onPage(key: string[]) {
  stop();
  client = newCache();
  const read = vi.fn(async () => "held"), leave = new QueryObserver(client, { queryKey: key, queryFn: read }).subscribe(() => {});
  stop = listen(client);
  return { read, leave };
}

test("who comes back to the page has what it shows read once, by the notices that begin again, and without them when they do not come", async () => {
  client.mount();
  const { read, leave } = onPage(["threads", "unit"]);
  Stream.all.at(-1)!.onopen();
  await vi.advanceTimersByTimeAsync(20_000);
  const first = read.mock.calls.length;
  look(true);
  await vi.advanceTimersByTimeAsync(60_000);
  look(false);
  await vi.advanceTimersByTimeAsync(300);
  expect(read.mock.calls.length).toBe(first);
  Stream.all.at(-1)!.onopen();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(read.mock.calls.length).toBe(first + 1);
  look(true);
  await vi.advanceTimersByTimeAsync(60_000);
  look(false);
  // No word of them, neither yes nor no.
  await vi.advanceTimersByTimeAsync(3_000);
  expect(read.mock.calls.length).toBe(first + 2);
  leave();
  client.unmount();
});

test("while notices come, what they speak for is not asked for again by going from page to page, and all else is as before", () => {
  const cache = newCache(), old = (key: string[]) => { cache.setQueryData(key, "held", { updatedAt: Date.now() - 60_000 }); return new QueryObserver(cache, { queryKey: key, queryFn: () => "new" }).getCurrentResult().isStale; };
  live.set(false);
  expect([old(["threads", "unit"]), old(["sessions"])]).toEqual([true, true]);
  live.set(true);
  expect([old(["threads", "unit"]), old(["sessions"])]).toEqual([false, true]);
  void cache.invalidateQueries({ queryKey: ["threads"] });
  expect(new QueryObserver(cache, { queryKey: ["threads", "unit"], queryFn: () => "new" }).getCurrentResult().isStale).toBe(true);
});

test("what no page shows does not outlast five minutes without notices, for nobody would have told that it may not be seen any more", () => {
  const { leave } = onPage(["threads", "unit"]);
  client.setQueryData(["claims", "unit"], "held");
  Stream.all.at(-1)!.onopen();
  const held = () => client.getQueryData(["claims", "unit"]);
  vi.advanceTimersByTime(10 * 60_000);
  expect(held()).toBe("held");
  look(true);
  vi.advanceTimersByTime(60_000);
  expect(held()).toBeUndefined();
  // A device that slept has not counted meanwhile: it is looked at before anything else is.
  client.setQueryData(["claims", "unit"], "held", { updatedAt: Date.now() - 6 * 60_000 });
  look(false);
  Stream.all.at(-1)!.onopen();
  expect(held()).toBeUndefined();
  leave();
});

test("a group that talks has its threads read every few seconds and not at every notice, and the last of them is not missed", async () => {
  const { read, leave } = onPage(["threads", "unit"]);
  await vi.advanceTimersByTimeAsync(100);
  const first = read.mock.calls.length, tell = () => Stream.all.at(-1)!.onmessage({ data: '{"contract":"graph","collection":"threads","kind":"content_changed"}' });
  tell();
  await vi.advanceTimersByTimeAsync(0);
  expect(read.mock.calls.length).toBe(first + 1);
  for (let i = 0; i < 9; i++) { tell(); await vi.advanceTimersByTimeAsync(1_000); }
  const during = read.mock.calls.length;
  expect(during).toBeLessThanOrEqual(first + 4);
  tell();
  await vi.advanceTimersByTimeAsync(10_000);
  expect(read.mock.calls.length).toBeGreaterThan(during);
  leave();
});

test("where no notices are served a page asks for them only now and then", () => {
  const until = (ms: number) => { for (let at = 0; at < ms; at += 1_000) { const last = Stream.all.at(-1)!; if (last.readyState !== Stream.CLOSED) last.refused(); vi.advanceTimersByTime(1_000); } };
  until(20 * 60_000);
  const before = Stream.all.length;
  until(60 * 60_000);
  expect(Stream.all.length - before).toBeLessThanOrEqual(6);
  expect(live.get()).toBe(false);
});

test("a page nobody looks at holds no stream", () => {
  look(true);
  expect(Stream.all[0]!.readyState).toBe(Stream.CLOSED);
  look(false);
  expect(Stream.all).toHaveLength(2);
  stop();
  expect(Stream.all[1]!.readyState).toBe(Stream.CLOSED);
});

/** A read that a page shows, with what it answers next. */
async function shown(key: string[], first: string[]) {
  const answer = { next: async (): Promise<string[]> => first };
  const read = new QueryObserver(client, { queryKey: key, queryFn: () => answer.next(), retry: false, staleTime: Infinity }), off = read.subscribe(() => {});
  await vi.advanceTimersByTimeAsync(0);
  return { answer, off, data: () => read.getCurrentResult().data };
}
const never = () => new Promise<string[]>(() => {});
const lose = () => Stream.all[0]!.onmessage({ data: '{"contract":"files","collection":"documents","kind":"access_changed"}' });

test("with whatever may no longer be seen the rooms go at once, and offline too, where no answer can come", async () => {
  const rooms = await shown(["rooms"], ["hikers", "flat"]), claims = await shown(["claims", "unit"], ["tea"]);
  // A page listens for the way back.
  client.mount();
  onlineManager.setOnline(false);
  vi.spyOn(navigator, "onLine", "get").mockReturnValue(false);
  lose();
  expect([rooms.data(), claims.data()]).toEqual([undefined, undefined]);
  rooms.answer.next = async () => ["flat"];
  onlineManager.setOnline(true);
  await vi.advanceTimersByTimeAsync(0);
  expect(rooms.data()).toEqual(["flat"]);
  rooms.off(); claims.off();
  client.unmount();
});

test("the beliefs keep their place while they are read again, but no longer than two seconds and not past a read that fails", async () => {
  const claims = await shown(["claims", "unit"], ["tea", "run"]);
  // One that no page shows need not stand anywhere until then.
  client.setQueryData(["claims", "other"], "held");
  claims.answer.next = async () => { await new Promise((go) => setTimeout(go, 1_500)); return ["run"]; };
  lose();
  await vi.advanceTimersByTimeAsync(1_400);
  expect([claims.data(), client.getQueryData(["claims", "other"])]).toEqual([["tea", "run"], undefined]);
  await vi.advanceTimersByTimeAsync(5_000);
  expect(claims.data()).toEqual(["run"]);
  claims.answer.next = never;
  lose();
  await vi.advanceTimersByTimeAsync(1_900);
  // What the page writes there itself is no answer.
  client.setQueryData(["claims", "unit"], ["run"]);
  expect(claims.data()).toEqual(["run"]);
  await vi.advanceTimersByTimeAsync(200);
  expect(claims.data()).toBeUndefined();
  claims.answer.next = async () => ["run"];
  await client.resetQueries({ queryKey: ["claims"] });
  claims.answer.next = async () => { throw new Error("away"); };
  lose();
  await vi.advanceTimersByTimeAsync(0);
  expect(claims.data()).toBeUndefined();
  claims.off();
});
