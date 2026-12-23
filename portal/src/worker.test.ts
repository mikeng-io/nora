import { readFileSync } from "node:fs";
import { join } from "node:path";
import { afterEach, expect, test, vi } from "vitest";

const code = readFileSync(join(import.meta.dirname, "../worker.js"), "utf8");
const KEPT = new Response("kept");
type Asked = { request: { method: string; mode: string; url: string }; respondWith: (answer: Promise<Response>) => void };

/** The worker with a server that gives this, and with the page kept or not. What it answers, or undefined where it lets a request pass. */
async function answers(server: () => Promise<Response>, { path = "/you", kept = true } = {}) {
  const heard: Record<string, (e: Asked) => void> = {};
  const caches = { match: async (of: string) => (kept && of === "/" ? KEPT : undefined), open: async () => ({}), keys: async () => [] };
  new Function("APP", "addEventListener", "caches", "fetch", "location", code)({ version: "1", files: [] }, (on: string, l: (e: Asked) => void) => { heard[on] = l; }, caches, server, { origin: "https://nora.example" });
  let answer: Promise<Response> | undefined;
  heard.fetch!({ request: { method: "GET", mode: "navigate", url: `https://nora.example${path}` }, respondWith: (a) => { answer = a; } });
  await vi.runAllTimersAsync();
  return answer;
}
const says = (status: number) => async () => ({ status }) as Response;

afterEach(() => { vi.useRealTimers(); });

test("a page opens from what is kept when the server is away, whoever says so for it, and any other answer is the server's own", async () => {
  vi.useFakeTimers();
  const got = async (status: number) => { const answer = await answers(says(status)); return answer === KEPT ? "kept" : answer?.status; };
  expect(await Promise.all([200, 404, 500, 501, 502, 503, 504, 520, 530].map(got))).toEqual([200, 404, 500, 501, "kept", "kept", "kept", "kept", "kept"]);
  expect(await answers(() => Promise.reject(new TypeError()))).toBe(KEPT);
  expect(await answers(() => new Promise(() => {}))).toBe(KEPT);
});

test("where no page is kept, the server is waited for and its own words are shown", async () => {
  vi.useFakeTimers();
  expect((await answers(says(502), { kept: false }))?.status).toBe(502);
  expect((await answers(() => new Promise((late) => setTimeout(late, 9_000, { status: 200 })), { kept: false }))?.status).toBe(200);
});

test("what the API gives to be opened is never answered with the app", async () => {
  vi.useFakeTimers();
  expect(await answers(says(502), { path: "/v1/files/blobs/a" })).toBeUndefined();
  // Nor is the way back from a platform's sign-in, whose address holds what it answered.
  expect(await answers(says(502), { path: "/self-service/methods/oidc/callback?code=c&state=s" })).toBeUndefined();
});
