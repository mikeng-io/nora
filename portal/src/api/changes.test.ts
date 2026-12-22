import { QueryClient } from "@tanstack/react-query";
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
const stale = (key: string[]) => client.getQueryState(key)?.isInvalidated;

test("a notice makes only what it names be read again, and what may no longer be seen goes at once", () => {
  const [stream] = Stream.all;
  stream!.onmessage({ data: '{"contract":"graph","collection":"messages","kind":"content_changed"}' });
  expect([stale(line("a")), stale(["claims"]), client.getQueryData(line("a"))]).toEqual([true, false, "said"]);
  stream!.onmessage({ data: '{"contract":"graph","collection":"messages","kind":"access_changed"}' });
  expect(client.getQueryData(line("a"))).toBeUndefined();
  for (const data of ["not json", "{}", '{"contract":"graph","collection":"else","kind":"access_changed"}']) stream!.onmessage({ data });
  expect(client.getQueryData(["claims"])).toBe("held");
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

test("a page nobody looks at holds no stream", () => {
  look(true);
  expect(Stream.all[0]!.readyState).toBe(Stream.CLOSED);
  look(false);
  expect(Stream.all).toHaveLength(2);
  stop();
  expect(Stream.all[1]!.readyState).toBe(Stream.CLOSED);
});
