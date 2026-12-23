import { InfiniteQueryObserver, QueryClient } from "@tanstack/react-query";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

type Row = { n: number; state?: string; step?: string };
let rows: Row[], asked: string[], hold: Promise<unknown> | null, down: boolean, leave: () => void;
const upTo = (last: number): Row[] => Array.from({ length: last }, (_, i) => ({ n: i + 1 }));

/** The room with Nora answering from `rows`, three to a page, read back as far as `pages`. A row with a state is the person's own. */
async function room(pages: number) {
  const { q } = await import("./queries"), { readNewest } = await import("./newest");
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const watched = new InfiniteQueryObserver(client, q.portalLines);
  leave = watched.subscribe(() => {});
  const now = () => watched.getCurrentResult();
  await vi.waitFor(() => expect(now().data).toBeDefined());
  while (now().data!.pages.length < pages) await watched.fetchNextPage();
  asked = [];
  const lines = () => [...(now().data?.pages ?? [])].reverse().flatMap((p) => p.payload!.lines);
  return { client, watched, now, notice: () => readNewest(client), ids: () => lines().map((l) => Number(l.id)), at: (n: number) => lines().find((l) => l.id === String(n)) };
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  [rows, asked, hold, down] = [[], [], null, false];
  vi.stubGlobal("fetch", async (r: Request) => {
    const cursor = new URL(r.url).searchParams.get("cursor");
    asked.push(cursor ?? "newest");
    // Answered from what is so when it is asked, however long the answer takes.
    const before = rows.filter((l) => !cursor || l.n < Number(cursor)), page = before.slice(-3).reverse();
    const items = page.map(({ n, state, step = null }) => ({ id: String(n), author: state ? "person" : "nora", text: `line ${n}`, sent_at: "2026-12-22T10:00:00Z", platform: "portal", attachments: [], reply_to: null, answer: state ? { state, step } : null }));
    const [status, body] = down ? [503, { outcome: "unavailable", payload: null }] : [200, { outcome: "ok", payload: { items, order: "x", complete: true, next_cursor: before.length > 3 ? String(page.at(-1)!.n) : null } }];
    await hold;
    return new Response(JSON.stringify({ when: "w", from: { source: "t", complete: true, failed: [] }, ...(body as object) }), { status: status as number, headers: { "Content-Type": "application/json" } });
  });
});
afterEach(() => { leave(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

test("while an answer is owed a notice reads only the newest page, and nothing that was read before is lost or doubled", async () => {
  rows = upTo(9);
  const c = await room(3), { listen } = await import("./changes");
  let stream!: { onmessage: (e: { data: string }) => void };
  vi.stubGlobal("EventSource", class { onmessage = () => {}; close() {} constructor() { stream = this; } });
  const stop = listen(c.client);
  for (const step of ["reading", "looking", "drafting"]) {
    rows = [...upTo(9), { n: 10, state: "working", step }];
    stream.onmessage({ data: '{"contract":"graph","collection":"messages","kind":"content_changed"}' });
    await vi.waitFor(() => expect(c.at(10)?.step).toBe(step));
  }
  stop();
  expect([asked, c.ids()]).toEqual([["newest", "newest", "newest"], [1, 2, 3, 4, 5, 6, 7, 8, 9, 10]]);
});

test("once it has come all is read again, so an older line that may no longer be seen goes", async () => {
  rows = [...upTo(9), { n: 10, state: "working" }];
  const c = await room(3);
  rows = [...rows.filter((l) => l.n !== 5 && l.n !== 10), { n: 10, state: "working", step: "writing" }];
  await c.notice();
  expect(c.ids()).toContain(5);
  rows = [...rows.slice(0, -1), { n: 10, state: "answered" }, { n: 11 }];
  await c.notice();
  expect(c.ids()).not.toContain(5);
  expect(c.at(10)!.answer).toBe("answered");
});

test("after a read that failed the next notice reads all again, so no line stays that may no longer be seen", async () => {
  rows = [...upTo(9), { n: 10, state: "working" }];
  const c = await room(3), { q } = await import("./queries");
  down = true;
  await c.client.invalidateQueries({ queryKey: q.portalLines.queryKey });
  [down, rows] = [false, rows.filter((l) => l.n !== 5)];
  await c.notice();
  expect([c.ids().includes(5), c.now().isError]).toEqual([false, false]);
});

test("where the newest page does not join on to what is held, all is read again and nothing is left out between them", async () => {
  rows = upTo(6);
  const c = await room(2);
  rows = [...upTo(10), { n: 11, state: "waiting" }];
  await c.notice();
  expect([asked[1], c.ids()]).toEqual(["newest", [6, 7, 8, 9, 10, 11]]);
});

test("an older message that is still owed its answer is read again too", async () => {
  rows = [{ n: 1 }, { n: 2, state: "working" }, ...upTo(7).slice(2), { n: 8, state: "waiting" }];
  const c = await room(3);
  rows[1] = { n: 2, state: "ended" };
  await c.notice();
  expect(c.at(2)!.answer).toBe("ended");
});

test("a notice while earlier lines are being read loses neither them nor what it told of", async () => {
  rows = [...upTo(8), { n: 9, state: "waiting" }];
  const c = await room(2);
  let go = () => {};
  hold = new Promise<void>((done) => (go = done));
  const earlier = c.watched.fetchNextPage();
  rows[8] = { n: 9, state: "working", step: "reading" };
  const read = c.notice();
  go();
  await Promise.all([earlier, read]);
  expect([asked, c.ids(), c.at(9)!.step]).toEqual([["4", "newest"], [1, 2, 3, 4, 5, 6, 7, 8, 9], "reading"]);
});

test("earlier lines asked for during the read of the newest page are kept", async () => {
  rows = [...upTo(8), { n: 9, state: "working", step: "reading" }];
  const c = await room(2);
  let go = () => {};
  hold = new Promise<void>((done) => (go = done));
  rows[8] = { n: 9, state: "working", step: "looking" };
  const read = c.notice();
  await vi.waitFor(() => expect(asked).toHaveLength(1));
  const earlier = c.watched.fetchNextPage();
  go();
  await Promise.all([earlier, read]);
  expect([c.ids(), c.at(9)!.step]).toEqual([[1, 2, 3, 4, 5, 6, 7, 8, 9], "looking"]);
});

test("what was let go of during the read does not come back with its answer", async () => {
  rows = [...upTo(5), { n: 6, state: "working" }];
  const c = await room(2);
  let go = () => {};
  hold = new Promise<void>((done) => (go = done));
  const read = c.notice();
  await vi.waitFor(() => expect(asked).toHaveLength(1));
  rows = [{ n: 6, state: "working" }];
  hold = null;
  await c.client.resetQueries({ queryKey: ["portal-lines"] });
  go();
  await read;
  expect(c.ids()).toEqual([6]);
});

test("a newest page that cannot be read is known to have failed, and what was read stays", async () => {
  rows = [...upTo(5), { n: 6, state: "working" }];
  const c = await room(2);
  down = true;
  await c.notice();
  expect([c.now().isRefetchError, c.ids()]).toEqual([true, [1, 2, 3, 4, 5, 6]]);
});
