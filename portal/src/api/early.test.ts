import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, test, vi } from "vitest";
import { askedEarly } from "./early";

const page = globalThis as { noraAsked?: object | undefined };
const ME = "/v1/management/identities?limit=1";
/** What stands in the head of the built page, at an address. What it asked. */
function head(at: string) {
  history.replaceState(null, "", at);
  const asks = vi.fn(async (_: string) => new Response("me"));
  vi.stubGlobal("fetch", asks);
  new Function(readFileSync(join(import.meta.dirname, "../../asker.js"), "utf8"))();
  return asks.mock.calls.map(([url]) => url);
}
const app = (url = location.origin + ME, method = "GET") => askedEarly({ method, url });
afterEach(() => { page.noraAsked = undefined; localStorage.clear(); history.replaceState(null, "", "/"); vi.useRealTimers(); vi.unstubAllGlobals(); });

test("who is signed in is asked before the app is there, and its own first question has that answer, once", async () => {
  expect(head("/threads/a")).toEqual([ME]);
  expect([app(`${location.origin}/v1/management/rooms`), app(undefined, "POST")]).toEqual([null, null]);
  expect(await (await app())!.text()).toBe("me");
  expect(app()).toBeNull();
});

test("where nobody has to be signed in, or a platform's answer is still in the address, nothing is asked", () => {
  for (const at of ["/sign-in", "/sign-in/issuer/login?login_challenge=c", "/privacy", "/terms", "/approve", "/self-service/methods/oidc/callback?code=c&state=s"]) expect([at, head(at)]).toEqual([at, []]);
  expect(app()).toBeNull();
});

test("an answer from before somebody signed in or out, or an old one, is not taken", () => {
  head("/");
  localStorage.setItem("nora/turn", "another");
  expect(app()).toBeNull();
  vi.useFakeTimers();
  head("/");
  vi.advanceTimersByTime(11_000);
  expect(app()).toBeNull();
});
