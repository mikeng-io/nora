import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { createMemoryHistory, createRootRoute, createRouter, RouterProvider } from "@tanstack/react-router";
import { act, createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, beforeEach, expect, test, vi } from "vitest";

type Item = { id: string; said_by: "person" | "nora"; text: string | null; files?: number; answer?: { state: string } | null };
type Op = { text: string; reply_to: { message_id: string; part: string | null } | null };
let root: Root | undefined;

/** The conversation on a page, over a room of these lines; `takes` is her outcome for a message. */
async function page(room: Item[], takes: (op: Op, nth: number) => string = () => "complete") {
  const from = { source: "t", complete: true, failed: [] }, posts: Op[] = [];
  vi.stubGlobal("fetch", async (r: Request) => {
    const answer = (body: object, status = 200) => new Response(JSON.stringify({ when: new Date().toISOString(), from, ...body }), { status, headers: { "Content-Type": "application/json" } });
    if (r.method === "POST") {
      const op = (await r.json()) as Op, outcome = takes(op, posts.push(op));
      return answer({ outcome, payload: outcome === "complete" ? { id: "op", kind: "message", message_id: `m${posts.length}`, recorded_at: "w" } : null });
    }
    if (!new URL(r.url).pathname.endsWith("/graph/messages")) return answer({ outcome: "nothing_found", payload: null });
    const items = room.map(({ files = 0, answer: stands = null, ...l }, i) => ({ ...l, said_at: new Date(1_700_000_000_000 + i * 60_000).toISOString(), platform: "portal", person_id: null, reply_to: null, answer: stands, attachments: Array(files).fill({ key: "k", media_type: "image/png" }) }));
    return answer({ outcome: "ok", payload: { items: items.reverse(), order: "x", complete: true, next_cursor: null } });
  });
  const { default: Conversation } = await import("./Conversation");
  const { session } = await import("../shell/session");
  const { writtenBy } = await import("./unsent");
  session.set({ ...session.get(), sure: true });
  writtenBy("a");
  const router = createRouter({ routeTree: createRootRoute({ component: () => createElement(Conversation, { onClose: () => {} }) }), history: createMemoryHistory() });
  const el = document.body.appendChild(document.createElement("div"));
  root = createRoot(el);
  await act(async () => { await router.load(); root!.render(createElement(QueryClientProvider, { client: new QueryClient({ defaultOptions: { queries: { retry: false } } }) }, createElement(RouterProvider, { router: router as never }))); });
  const settled = (is: () => void) => act(async () => vi.waitFor(is));
  await settled(() => expect(el.querySelectorAll(".m").length).toBeGreaterThanOrEqual(room.length));
  const line = (words: string) => [...el.querySelectorAll<HTMLElement>(".m")].findLast((m) => m.textContent!.includes(words))!;
  const press = (within: HTMLElement, name: string) => act(async () => [...within.querySelectorAll("button")].find((b) => (b.ariaLabel ?? b.getAttribute("aria-label") ?? b.textContent) === name)!.click());
  const buttons = (within: HTMLElement) => [...within.querySelectorAll("button")].map((b) => b.getAttribute("aria-label") ?? b.textContent);
  const say = (text: string) => act(async () => {
    const box = el.querySelector("textarea")!;
    Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")!.set!.call(box, text);
    box.dispatchEvent(new Event("input", { bubbles: true }));
    await Promise.resolve();
    el.querySelector<HTMLButtonElement>(".comp .b.pri")!.click();
  });
  return { el, posts, settled, line, press, buttons, say };
}

beforeEach(() => {
  vi.resetModules();
  vi.stubEnv("VITE_NORA_DATA", "api");
  vi.stubGlobal("IS_REACT_ACT_ENVIRONMENT", true);
  const Watch = class { observe() {} unobserve() {} disconnect() {} };
  vi.stubGlobal("ResizeObserver", Watch);
  vi.stubGlobal("IntersectionObserver", Watch);
  HTMLCanvasElement.prototype.getContext = (() => null) as never;
  Element.prototype.scrollTo = () => {};
  Object.defineProperty(navigator, "locks", { configurable: true, value: { request: (_: string, __: unknown, work: () => Promise<void>) => work() } });
  localStorage.clear();
});
afterEach(async () => { await act(async () => root?.unmount()); document.body.replaceChildren(); vi.unstubAllEnvs(); vi.unstubAllGlobals(); });

test("a line of hers is answered by its button, unless she said nothing in it", async () => {
  const c = await page([{ id: "1", said_by: "nora", text: "Monday at nine." }, { id: "2", said_by: "nora", text: null, files: 1 }]);
  expect(c.buttons(c.line("Sent a file"))).not.toContain("Reply to this");
  await c.press(c.line("Monday"), "Reply to this");
  await c.say("why nine?");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "why nine?", reply_to: { message_id: "1", part: null } }]));
});

test("said again, a refused answer to her goes without her line, and one not allowed just then goes with it", async () => {
  const c = await page([{ id: "1", said_by: "nora", text: "Monday at nine." }], (_, nth) => (nth === 1 ? "denied" : nth === 2 ? "rejected" : "complete"));
  await c.press(c.line("Monday"), "Reply to this");
  await c.say("why nine?");
  await c.settled(() => expect(c.buttons(c.line("why nine?"))).toContain("Send again"));
  await c.press(c.line("why nine?"), "Send again");
  await c.settled(() => expect(c.buttons(c.line("why nine?"))).toContain("Send it without the reply"));
  await c.press(c.line("why nine?"), "Send it without the reply");
  await c.settled(() => expect(c.posts.map((o) => o.reply_to?.message_id ?? null)).toEqual(["1", "1", null]));
});

test("where no answer will come it is said, and the last thing said can be asked again", async () => {
  const c = await page([{ id: "1", said_by: "person", text: "first", answer: { state: "ended" } }, { id: "2", said_by: "person", text: "second", answer: { state: "ended" } }]);
  expect(c.line("first").textContent).toContain("No answer to this");
  expect(c.buttons(c.line("first"))).toEqual([]);
  await c.press(c.line("second"), "Ask again");
  await c.settled(() => expect(c.posts).toMatchObject([{ text: "second" }]));
  expect(c.buttons(c.line("second"))).toEqual([]);
});

test("she is shown at work on what she has, and nothing is shown where it is not known", async () => {
  const c = await page([{ id: "1", said_by: "person", text: "hello", answer: { state: "working" } }]);
  expect(c.el.querySelector(".working")!.textContent).toContain("Nora is on it");
  await act(async () => root!.unmount());
  const other = await page([{ id: "1", said_by: "person", text: "hello", answer: { state: "unknown" } }]);
  expect(other.el.querySelector(".working")).toBeNull();
  expect(other.line("hello").textContent).not.toContain("No answer");
});
