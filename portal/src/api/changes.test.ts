import { InfiniteQueryObserver, QueryClient, QueryObserver } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { listen, live } from "./changes";

class Stream {
  static CLOSED = 2;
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
afterEach(() => { stop(); vi.useRealTimers(); vi.unstubAllGlobals(); });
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

test("a notice that a part of her is in another state has all of them read again", () => {
  client.setQueryData(["health", "parts"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"system","collection":"health","kind":"content_changed"}' });
  expect([stale(["health", "parts"]), stale(["claims"])]).toEqual([true, false]);
});

test("the graph is read again on a notice of what is held, and is let go of when less may be seen", () => {
  client.setQueryData(["graph"], "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"content_changed"}' });
  expect([stale(["graph"]), stale(["claims"]), stale(["rooms"]), client.getQueryData(["graph"])]).toEqual([true, true, undefined, "held"]);
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"holdings","kind":"access_changed"}' });
  expect(client.getQueryData(["graph"])).toBeUndefined();
});

test("the threads are read again on a notice of theirs, the one that is open too, and nothing else is", () => {
  const all = [["threads", "unit"], ["thread", "a"], ["graph"]];
  for (const key of all) client.setQueryData(key, "held");
  Stream.all[0]!.onmessage({ data: '{"contract":"graph","collection":"threads","kind":"content_changed"}' });
  expect(all.map(stale)).toEqual([true, true, false]);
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

test("with whatever may no longer be seen, the rooms and what Nora believes are read again: they keep their place until she answers, and go when she cannot", async () => {
  const lost = () => Stream.all[0]!.onmessage({ data: '{"contract":"files","collection":"documents","kind":"access_changed"}' });
  let answer: () => Promise<string[]> = async () => ["hikers", "flat"];
  const rooms = new QueryObserver(client, { queryKey: ["rooms"], queryFn: () => answer(), retry: false, staleTime: Infinity }), off = rooms.subscribe(() => {});
  await vi.advanceTimersByTimeAsync(0);
  let say = (_: string[]) => {};
  answer = () => new Promise((go) => { say = go; });
  lost();
  // What no page shows need not stand anywhere until then.
  expect([rooms.getCurrentResult().data, client.getQueryData(["claims"])]).toEqual([["hikers", "flat"], undefined]);
  say(["flat"]);
  await vi.advanceTimersByTimeAsync(0);
  expect(rooms.getCurrentResult().data).toEqual(["flat"]);
  answer = async () => { throw new Error("away"); };
  lost();
  await vi.advanceTimersByTimeAsync(0);
  expect(rooms.getCurrentResult()).toMatchObject({ data: undefined, status: "error" });
  off();
});
