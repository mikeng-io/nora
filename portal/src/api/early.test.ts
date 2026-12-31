import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { writtenBy } from "../conversation/unsent";
import { askedEarly, forgetEarly } from "./early";

const ME = "/v1/management/identities?limit=1", ROOMS = "/v1/management/rooms", THREADS = "/v1/graph/threads?unit=a";
let order: string[] = [], asks = vi.fn(async (path: string) => new Response(path));
/** What stands in the head of the built page, at an address, where this person was last signed in and in these units. What it asked. */
function head(at: string, who?: string, units = "a b") {
  history.replaceState(null, "", at);
  if (who) { localStorage.setItem("nora/last", who); localStorage.setItem(`nora/${who}/units`, units); }
  asks = vi.fn(async (path: string) => { order.push(path); return new Response(path); });
  vi.stubGlobal("fetch", asks);
  new Function(readFileSync(join(import.meta.dirname, "../../asker.js"), "utf8"))();
  return asks.mock.calls.map(([url]) => url);
}
const app = async (path = ME, method = "GET") => (await askedEarly({ method, url: location.origin + path }))?.text() ?? null;
beforeEach(() => { order = []; vi.stubGlobal("EventSource", class { constructor(url: string) { order.push(url); } close() {} }); });
afterEach(() => { forgetEarly(); vi.restoreAllMocks(); writtenBy(null); localStorage.clear(); history.replaceState(null, "", "/"); vi.useRealTimers(); vi.unstubAllGlobals(); });

test("who is signed in is asked before the app is there, and its own first question has that answer, once", async () => {
  expect(head("/threads/a")).toEqual([ME]);
  expect([await app(ROOMS), await app(ME, "POST")]).toEqual([null, null]);
  expect(await app()).toBe(ME);
  expect(await app()).toBeNull();
});

test("where nobody has to be signed in, or a platform's answer is still in the address, nothing is asked", async () => {
  for (const at of ["/sign-in", "/sign-in/issuer/login?login_challenge=c", "/privacy", "/terms", "/sign-in/issuer/code?device_challenge=c", "/set-up", "/self-service/methods/oidc/callback?code=c&state=s"]) expect([at, head(at, "ines")]).toEqual([at, []]);
  expect(await app()).toBeNull();
});

test("beside it goes what the opened page shows, for whoever was here last and the units they are in", () => {
  expect(head("/", "ines")).toEqual([ME, ROOMS, THREADS, "/v1/graph/drafts?limit=50", "/v1/presence/places?limit=50"]);
  expect(head("/?unit=b", "ines")).toContain("/v1/graph/threads?unit=b");
  expect(head("/you", "ines")).toEqual([ME, ROOMS, "/v1/graph/claims?unit=a", "/v1/graph/claims?unit=b"]);
  // A page that is none of these, or one without the name of what it shows, asks nothing more.
  expect([head("/settings", "ines"), head("/rooms", "ines")]).toEqual([[ME], [ME, ROOMS]]);
  expect(head("/threads/a%20b", "ines").at(-1)).toBe("/v1/graph/threads/a%20b");
});

test("what somebody may see is given to them alone: never before Nora said who it is, nor where it is another", async () => {
  head("/", "ines");
  expect(await app(THREADS)).toBeNull();
  head("/", "ines");
  expect(await app()).toBe(ME);
  writtenBy("theo");
  expect(await app(THREADS)).toBeNull();
  // Nor is any other of them there after that.
  writtenBy("ines");
  expect(await app(ROOMS)).toBeNull();
  head("/", "ines");
  expect([await app(), await app(THREADS), await app(THREADS)]).toEqual([ME, THREADS, null]);
});

test("an answer from before somebody signed in or out, or an old one, is not taken", async () => {
  writtenBy("ines");
  head("/", "ines");
  localStorage.setItem("nora/turn", "another");
  expect([await app(), await app(THREADS)]).toEqual([null, null]);
  head("/", "ines");
  expect(await app(ROOMS)).toBe(ROOMS);
  localStorage.setItem("nora/turn", "a third");
  expect(await app(THREADS)).toBeNull();
  vi.useFakeTimers();
  head("/", "ines");
  vi.advanceTimersByTime(11_000);
  expect(await app(THREADS)).toBeNull();
});

test("the notices are opened before what is shown is asked for, only while the page is looked at and somebody was here", () => {
  head("/you", "ines", "a");
  expect(order).toEqual(["/v1/changes", ME, ROOMS, "/v1/graph/claims?unit=a"]);
  localStorage.clear();
  head("/you");
  vi.spyOn(document, "hidden", "get").mockReturnValue(true);
  head("/you", "ines", "a");
  expect(order.filter((path) => path === "/v1/changes")).toHaveLength(1);
});
