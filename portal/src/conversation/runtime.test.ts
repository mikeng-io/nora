import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

type Line = { id: string; author: "person" | "nora"; text: string; sent_at: string };
type Op = { id: string; text: string; reply_to: { message_id: string; part: string | null } | null };
const said = (n: number, by: Line["author"] = "nora"): Line => ({ id: String(n), author: by, text: `line ${n}`, sent_at: new Date(1_700_000_000_000 + n * 60_000).toISOString() });

const up: Root[] = [];
/** The conversation as a page holds it, with Nora answering from `lines`, two to a page; `takes` is what she does with a message. */
async function conversation(lines: Line[], takes: (op: Op) => [number, unknown], waits = false) {
  const from = { source: "t", complete: true, failed: [] }, posts: Op[] = [];
  const answer = (status: number, body: object) => new Response(JSON.stringify({ when: "w", from, ...body }), { status, headers: { "Content-Type": "application/json" } });
  vi.stubGlobal("fetch", async (r: Request) => {
    const url = new URL(r.url);
    if (r.method === "POST") {
      const op = (await r.json()) as Op;
      posts.push(op);
      const [status, body] = takes(op);
      return answer(status, body as object);
    }
    const end = Number(url.searchParams.get("cursor") ?? lines.length), start = Math.max(0, end - 2);
    const items = lines.slice(start, end).reverse().map((l) => ({ ...l, platform: "portal", attachments: [], reply_to: null }));
    return answer(200, { outcome: "ok", payload: { items, order: "x", complete: true, next_cursor: start ? String(start) : null } });
  });
  const { useConversation } = await import("./runtime");
  const { mark, say, unsent, writtenBy } = await import("./unsent");
  const { partOf } = await import("./lines");
  const { session } = await import("../shell/session");
  session.set({ ...session.get(), sure: true });
  writtenBy("a");
  let held!: ReturnType<typeof useConversation>;
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const root = createRoot(document.createElement("div"));
  up.push(root);
  await act(async () => root.render(createElement(QueryClientProvider, { client }, createElement(() => ((held = useConversation(waits)), null)))));
  const messages = () => held.runtime.thread.getState().messages;
  return { say, mark, writtenBy, back: () => messages().map((m) => (m.metadata.custom as { held?: boolean }).held), partOf, unsent, posts, client, held: () => held, texts: () => messages().map((m) => (m.content[0] as { text: string }).text), when: () => messages().map((m) => (m.metadata.custom as { when: string }).when) };
}
const settled = (is: () => void) => act(async () => vi.waitFor(is));

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  let last = Promise.resolve();
  Object.defineProperty(navigator, "locks", { configurable: true, value: { request: (_: string, __: unknown, work: () => Promise<void>) => (last = last.then(work)) } });
  localStorage.clear();
});
afterEach(async () => { vi.useRealTimers(); for (const page of up.splice(0)) await act(async () => page.unmount()); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

test("where the person went back, new lines do not push the oldest out", async () => {
  const lines = [1, 2, 3, 4].map((n) => said(n));
  const c = await conversation(lines, () => [500, {}]);
  await settled(() => expect(c.texts()).toEqual(["line 3", "line 4"]));
  await act(async () => void c.held().runtime.thread.loadEarlier?.());
  await settled(() => expect(c.texts()).toEqual(["line 1", "line 2", "line 3", "line 4"]));
  lines.push(said(5), said(6), said(7));
  await act(async () => c.client.invalidateQueries({ queryKey: ["portal-lines"] }));
  await settled(() => expect(c.texts()).toEqual([1, 2, 3, 4, 5, 6, 7].map((n) => `line ${n}`)));
});

test("a refused message stands as refused and lets the next one go", async () => {
  const c = await conversation([], ({ id, text }) => (text === "no" ? [200, { outcome: "denied", payload: null }] : [200, { outcome: "complete", payload: { id, kind: "message", subject: "9", outcome: "complete", recorded_at: "w" } }]));
  await act(async () => { c.say("no", null); c.say("yes", null); });
  await settled(() => expect(c.posts.map((p) => p.text)).toEqual(["no", "yes"]));
  await settled(() => expect(c.unsent.get().waiting).toMatchObject([{ text: "no", refused: "denied" }, { text: "yes", line: "9" }]));
  expect(c.when()[0]).toBe("You may not talk with Nora here. Whoever looks after your group can allow it.");
});

test("an answer to a line of hers goes with the words picked, read out of her line though it is on no page yet", async () => {
  const lines = [{ ...said(1), text: "Monday at nine, with the form." }, said(2), said(3), said(4)];
  const c = await conversation(lines, ({ id }) => [200, { outcome: "complete", payload: { id, kind: "message", subject: "9", outcome: "complete", recorded_at: "w" } }]);
  await settled(() => expect(c.texts()).toEqual(["line 3", "line 4"]));
  await act(async () => c.say("which form?", null, { line: "1", part: c.partOf(lines[0]!.text, "with the form") }));
  await settled(() => expect(c.posts).toMatchObject([{ text: "which form?", reply_to: { message_id: "1", part: "with the form" } }]));
});

test("a message without an answer says so and that she may have it, also after a reload, and only those behind it can be taken back", async () => {
  vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
  let up = false;
  const c = await conversation([], ({ id }) => (up ? [200, { outcome: "complete", payload: { id, kind: "message", subject: "9", outcome: "complete", recorded_at: "w" } }] : [503, {}]));
  await act(async () => { c.say("first", null); c.say("second", null); });
  await settled(() => expect(c.when()).toEqual(["No answer yet. Trying again. Nora may already have it.", "Waiting to send"]));
  expect([c.back(), c.posts.map((p) => p.text)]).toEqual([[false, true], ["first"]]);
  c.writtenBy(null);
  c.writtenBy("a");
  expect(c.unsent.get().waiting).toMatchObject([{ text: "first", tried: true, unanswered: true }, { text: "second" }]);
  up = true;
  await act(async () => void (await vi.advanceTimersByTimeAsync(5_100)));
  await vi.waitFor(async () => { await act(async () => {}); expect(c.posts.map((p) => p.text)).toEqual(["first", "first", "second"]); });
  expect(new Set(c.posts.slice(0, 2).map((p) => p.id)).size).toBe(1);
});

test("while nothing can be sent, only what never left can be taken back", async () => {
  const c = await conversation([], () => [503, {}], true);
  await act(async () => { c.say("first", null); c.say("second", null); });
  await act(async () => c.mark(c.unsent.get().waiting[0]!.id, { tried: true }));
  expect([c.when(), c.back(), c.posts]).toEqual([["Waiting to send again. Nora may already have it.", "Waiting to send"], [false, true], []]);
});
